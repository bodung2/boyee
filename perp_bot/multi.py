"""하루 한 번 목표 비중으로 맞추는 전략들(실제 운용용). 대시보드에서 여러 개를 고를 수 있다.

전략마다 실험실 매매법(perp_bot/lab/strategies.py)을 하이퍼리퀴드 일봉·펀딩으로 그대로 돌려
① 지난 성적(하루 수익) ② 오늘 들고 있어야 할 코인별 비중을 함께 얻는다. 매매법 코드는 실험실과 같다.

- 전략1 장세 따라 바꾸기(regime): BTC가 100일 평균 위면 추세·모멘텀 5개, 아래면 눌림목 2개·펀딩 1개.
  각 묶음 안에서는 지난 90일 흔들림의 역수로 나눈다(같은 위험). 실험실 검증의 ③에서
  손절·익절 주문이 따로 필요한 '눌림목 + 손절·익절 고정'만 뺐다(빼도 성적이 같거나 낫다).
- 전략2 상승장 강한 코인만 롱(mom_long): BTC가 100일 평균 위일 때만 지난 30일 가장 강한 20% 코인 롱.
- 전략3 8개 같은 위험(parity): 위 8개 매매법을 같은 위험으로 늘 섞는다. 수익은 작고 낙폭이 가장 작다.
- 전략4 장세 따라 바꾸기 · 최소 분산 섞기(regime_mv): 전략1과 같은데 묶음 안 몫을 최소 분산(지난 180일 공분산,
  하나 최대 50%)으로 나눈다. 비슷하게 움직이는 추세 매매법 셋을 한 몫쯤으로 줄인다(perp_bot/lab/fusion.py 검증).

모든 전략은 지난 90일 흔들림으로 연 30%에 맞추고 배율 3배까지(미리 알 수 있는 값만 쓴다).
여러 개를 고르면 계좌를 똑같이 나눈다(비중을 평균).
"""
from __future__ import annotations

import logging
import math
from contextlib import contextmanager
from dataclasses import dataclass
from unittest import mock

import numpy as np
import pandas as pd

from . import chainflow, dip, listing
from .lab import strategies as S

log = logging.getLogger(__name__)

TREND = {"tr_tsmom": {"n": 20}, "tr_ma": {"f": 10, "s": 50}, "pt_alligator": {"tf": "1d"},
         "xs_mom_long": {"look": 30}, "xs_mom": {"look": 14}}
CALM = {"sw_pullback": {"th": 30}, "sw_ndown": {"n": 2}, "fd_xs": {"look": 3}}
PARTS = {**TREND, **CALM}
TARGET_VOL, MAX_GROSS, MAX_COIN = 0.30, 3.0, 1.0
REGIME_DAYS = 100


@dataclass(frozen=True)
class Strat:
    key: str
    name: str
    desc: str


STRATS = {s.key: s for s in [
    Strat("regime", "전략1 장세 따라 바꾸기",
          "BTC가 100일 평균 위(상승장)면 오르는 코인을 따라가는 추세·모멘텀 5개, 아래(약세·횡보장)면 눌린 코인을 잡는 눌림목 2개 + 펀딩 쏠림 반대 1개. 롱·숏 모두."),
    Strat("mom_long", "전략2 상승장 강한 코인만 롱",
          "BTC가 100일 평균 위일 때만 지난 30일 가장 강한 20% 코인(보통 4~6개) 롱, 아니면 쉰다. 롱만."),
    Strat("parity", "전략3 8개 같은 위험",
          "장세를 보지 않고 8개 매매법을 늘 같은 위험으로 섞는다. 수익은 작고 낙폭이 가장 작다."),
    Strat("regime_mv", "전략4 장세 따라 바꾸기 · 최소 분산 섞기",
          "전략1과 같은 장세 판단·매매법인데, 묶음 안 몫을 '최소 분산'(서로 비슷하게 움직이는 매매법은 덜, 따로 움직이는 매매법은 더, "
          "하나 최대 50%)으로 나눈다. 롱·숏 모두."),
    Strat("d15", "전략5 D 자동 전환 · 상위 15개 · 코인당 30%",
          "전략4의 8개 매매법 + 저변동성 롱숏. 매주 월요일 BTC가 100일 평균 위면 거래대금 상위 15개만, 아니면 전체에서 고르고, "
          "코인 하나는 전략 가치의 30%까지. 약세장에 오르는 코인이 30% 이상이면 눌림목 50%·펀딩 30%·저변동성 20%. "
          "순위로 고르는 매매법은 매일 7분의 1씩 갈아탄다. 롱·숏 모두."),
    Strat("d15_dip", "전략6 전략5 + 폭락 되돌림 50%",
          "전략5를 그대로 돌리면서, BTC가 하루 4% 넘게 빠진 때만 급락한 변동성 큰 코인을 전략 가치의 최대 50%까지 더 산다(한 코인 5%, "
          "+20%에 팔거나 72시간 뒤 정리). 전략5가 들어 있으니 전략5와 함께 고르지 말고 바꿔서 쓴다."),
    Strat("d15_dip_list", "전략7 전략6 + 원화 상장 숏",
          "전략6을 그대로 돌리면서, 빗썸 원화 마켓에 새로 올라온 코인을 상장 다음 날부터 30일 숏하고 같은 금액만큼 BTC를 롱한다(한 코인 5~10%, "
          "합 50%까지, 150% 오르면 손절). 전략5·6이 들어 있으니 함께 고르지 말고 바꿔서 쓴다."),
    Strat("d15_dip_list_chain", "전략8 전략7 + 온체인 신호",
          "전략7을 그대로 돌리면서, 거래소로 새 달러(스테이블코인)가 많이 들어오면 BTC를 최대 30% 롱·적으면 숏하고, 실제로 더 쓰이기 시작한 코인 롱·덜 쓰이는 "
          "코인 숏을 합계 50% 얹는다. 전략5·6·7이 들어 있으니 함께 고르지 말고 바꿔서 쓴다."),
]}
MV = {"look": 180, "shrink": 0.5, "cap": 0.5, "every": 7}
DEFAULT = ("regime",)

# 화면에 보일 '어떤 기준으로 투자하나' 설명. 매매법별 (쓰는 설정, 규칙 한 줄).
PART_TEXT = {
    "tr_tsmom": ("20일", "코인마다 지난 20일 동안 올랐으면 롱, 내렸으면 숏"),
    "tr_ma": ("10일·50일", "10일 평균이 50일 평균 위면 롱, 아래면 숏"),
    "pt_alligator": ("하루 봉", "평균선 5·8·13이 정배열이고 종가가 직전 고점(프랙탈)을 넘으면 롱, 가운데 선(8)을 깨면 정리. 숏은 반대"),
    "xs_mom_long": ("30일", "매주 지난 30일 가장 많이 오른 20% 코인 롱"),
    "xs_mom": ("14일", "매주 지난 14일 가장 많이 오른 20%는 롱, 가장 많이 빠진 20%는 숏"),
    "sw_pullback": ("RSI 30", "추세가 강한 코인이 잠깐 눌리면(3일 RSI 30 미만) 롱, 반등(RSI 70 초과)하거나 10일 지나면 정리. 하락 추세는 반대로 숏"),
    "sw_ndown": ("2일", "상승 추세 코인이 이틀 연속 내리면 롱, 5일 평균 위로 오거나 10일 지나면 정리. 하락 추세는 반대"),
    "low": ("20일", "지난 20일 하루 수익 변동(표준편차)이 가장 작은 20%는 롱, 가장 큰 20%는 숏(덜 흔들리는 코인이 오래 버팀)"),
    "dip": ("1시간 봉", "BTC가 24시간 4% 넘게 빠졌을 때, 1시간 RSI14가 30 미만이고 변동성(168시간 표준편차)이 2.29% 이상인 코인을 많이 빠진 것부터 롱. "
            "+20%면 팔고, 아니면 72시간 뒤 정리. 손절 없음"),
    "lst": ("빗썸 새 상장", "하이퍼리퀴드에 이미 있던 코인이 빗썸 원화 마켓에 새로 올라오면 다음 날 01시(UTC)부터 숏 + 같은 금액 BTC 롱. 상장날 거래량이 직전 20일 "
            "중앙의 1.6배 이하면 10%, 넘으면 5%. 30일 뒤 정리, 150% 오르면 손절"),
    "usd": ("7일", "거래소로 들어온 USDT·USDC에서 나간 것을 뺀 값과 USDC 순발행을 지난 1년과 견줘, 많으면 BTC 롱·적으면 숏(최대 30%)"),
    "use": ("7일·30일", "탈중앙 거래대금(체인 코인)이나 활성 주소(이더리움 토큰)가 지난 30일보다 늘어난 위 20% 코인은 롱, 줄어든 아래 20%는 숏. 7일에 나눠 갈아탐"),
    "fd_xs": ("3일", "매주 최근 3일 펀딩비가 가장 낮은 20%는 롱, 가장 높은 20%는 숏(쏠림 반대 + 펀딩 차이 받기)"),
}
_SIZING = ["묶음 안 매매법은 '같은 위험'으로 나눈다: 최근 90일 덜 흔들린 매매법에 돈을 더, 많이 흔들린 매매법엔 덜.",
           "합친 결과의 1년 흔들림을 30%에 맞춘다. 그래서 장이 거칠면 포지션이 작아지고(배율 0.3배 안팎), 잔잔하면 커진다(최대 3배).",
           "코인 하나는 전략 가치의 1배, 합계는 3배까지. 대상은 하이퍼리퀴드 대형 코인 30개 남짓, 롱·숏 모두.",
           "매일 한국 9시 10분쯤 전날 하루 봉까지 보고 목표 비중으로 맞춘다. 목표와 10% 안쪽·10달러 미만 차이는 주문하지 않는다."]
_GUARD = "멈추는 기준: 전략 가치가 시작보다 '전략 손절선'(기본 35%)만큼 빠지면 그 전략만 정리, 계좌가 처음 잔고의 2/3 아래면 전부 정리."
EXPLAIN = {
    "regime": {"how": ["장세를 먼저 본다: BTC 종가가 최근 100일 평균보다 위면 '상승장', 아래면 '약세·횡보장'.",
                       "상승장에선 오르는 코인을 따라가는 추세·모멘텀 5개, 약세·횡보장에선 짧게 눌린 것을 잡는 눌림목 2개 + 펀딩 쏠림 반대 1개를 쓴다.",
                       "왜: 코인은 상승장에서 '오른 것이 더 오르는' 힘이 강하고, 하락·횡보장에선 추세 추종이 자주 속아 손해가 컸다(실험실 검증)."],
               "groups": [{"when": "BTC가 100일 평균 위(상승장)", "keys": list(TREND)},
                          {"when": "BTC가 100일 평균 아래(약세·횡보장)", "keys": list(CALM)}],
               "sizing": _SIZING, "guard": _GUARD},
    "mom_long": {"how": ["BTC 종가가 최근 100일 평균 위일 때만 투자하고, 아래면 쉰다(포지션 없음).",
                         "투자할 땐 매주 지난 30일 가장 많이 오른 20% 코인을 같은 금액으로 롱. 숏은 하지 않는다.",
                         "왜: 하락장을 통째로 피하고 상승장의 주도 코인만 탄다. 코인 수가 적어(보통 4~6개) 작은 계좌에도 맞다."],
                 "groups": [{"when": "BTC가 100일 평균 위", "keys": ["xs_mom_long"]}],
                 "sizing": _SIZING[1:], "guard": _GUARD},
    "regime_mv": {"how": ["장세 판단과 매매법 8개는 전략1과 똑같다(BTC가 100일 평균 위면 추세·모멘텀 5개, 아래면 눌림목 2개 + 펀딩 1개).",
                          "다른 점은 묶음 안에서 돈을 나누는 법: 지난 180일 매매법끼리 얼마나 같이 움직였는지(공분산)를 보고 묶음 전체의 "
                          "흔들림이 가장 작아지게 나눈다. 모멘텀·이동평균·앨리게이터는 상관 0.75~0.88로 사실상 같은 매매법이라 셋이 합쳐 "
                          "한 몫쯤만 받고, 따로 움직이는 상대 강도·눌림목·펀딩이 더 받는다.",
                          "왜: 과거 수익을 보고 고르지 않고(흔들림·상관만 씀) 겹치는 위험만 줄여서 과적합 위험이 작다. 융합 검증(perp_bot/lab/fusion.py)에서 "
                          "바이낸스 2021~ 샤프 1.22 → 1.39, 하이퍼리퀴드 2024~ 1.18 → 1.56, 하이퍼리퀴드 낙폭 −32% → −21%. "
                          "다만 2021년(강한 상승장)은 전략1보다 못했다(0.96 대 1.20)."],
                  "groups": [{"when": "BTC가 100일 평균 위(상승장)", "keys": list(TREND)},
                             {"when": "BTC가 100일 평균 아래(약세·횡보장)", "keys": list(CALM)}],
                  "sizing": ["묶음 안 몫 = 최소 분산(지난 180일 공분산을 대각 쪽으로 반 줄여 씀, 몫은 0 이상·하나 최대 50%, 1주마다 다시 계산)."]
                            + _SIZING[1:], "guard": _GUARD},
    "d15": {"how": ["매주 월요일(UTC) 마감에 BTC 종가가 100일 평균 위면 다음 한 주는 'TOP15', 아니면 'ALL'.",
                    "TOP15 = 30일 평균 거래대금 상위 15개(BROAD 40개 중 하이퍼리퀴드에서 날마다 자격 있는 코인). 주중에 빠진 코인은 채우지 않는다.",
                    "두 모드 모두 매일 계산: 그날 BTC가 100일 평균 위면 추세·모멘텀 5개, 아래면 눌림목 2개 + 펀딩 1개를 최소 분산으로 섞는다. "
                    "약세장인데 20일 수익이 양수인 코인이 30% 이상이면 눌림목 합 50%, 펀딩 30%, 저변동성 롱숏 20%로 바꾼다.",
                    "순위로 고르는 매매법 4개(14일 강약·30일 강한 코인·펀딩·저변동성)는 월요일에 한꺼번에가 아니라 매일 7분의 1씩 갈아탄다. "
                    "요일만 바꿔도 결과가 크게 갈려서(샤프 1.6~2.4) 그 운을 줄이려는 것이고, 수익을 더 내려는 것은 아니다(2027-01-01부터).",
                    "왜: 월요일에 한꺼번에 갈아타던 원안의 Codex 검증(D_FINAL_BTC15_CAP30)에서 하이퍼리퀴드 600달러 2025-12~2026-11 +146.8%(낙폭 −10.0%), "
                    "바이낸스 2020-09~ 연 65.3%(낙폭 −36.2%). ZEC·NEAR를 빼면 +18.2%로 특정 코인 의존이 크다."],
            "groups": [{"when": "BTC가 100일 평균 위(상승장)", "keys": list(TREND)},
                       {"when": "BTC가 100일 평균 아래(약세·횡보장) · 20일 오른 코인이 30% 미만 — 최소 분산으로 섞기", "keys": list(CALM)},
                       {"when": "BTC가 100일 평균 아래(약세·횡보장) · 20일 오른 코인이 30% 이상 — 눌림목 합 50%·펀딩 30%·저변동성 20% 고정",
                        "keys": [*CALM, "low"]}],
            "sizing": [_SIZING[1], "코인 하나는 마지막에 전략 가치의 ±30%로 자른다(남는 몫은 다시 나누지 않음). 합계는 3배까지.",
                       _SIZING[3]], "guard": _GUARD},
    "parity": {"how": ["장세를 보지 않고 8개 매매법을 늘 같은 위험으로 섞는다.",
                       "왜: 서로 다르게 움직이는 매매법을 섞으면 하나가 틀려도 다른 것이 받쳐 줘 낙폭이 가장 작다. 대신 수익도 작다."],
               "groups": [{"when": "늘", "keys": list(PARTS)}],
               "sizing": _SIZING, "guard": _GUARD},
}


EXPLAIN["d15_dip"] = {
    "how": [*EXPLAIN["d15"]["how"][:4],
            "여기에 '폭락 되돌림'을 얹는다: 매시 정각 BTC가 24시간 4% 넘게 빠졌는지 보고, 그럴 때만 급락한 코인을 산다. 평소에는 전략5와 똑같다.",
            "두 몫을 코인마다 더해 한 번에 주문한다. 전략5가 숏인 코인에 되돌림 신호가 나면 그만큼 상쇄된다.",
            "왜: 바이낸스 2020-07~2026-11에서 전략5만 연 +69%·낙폭 −39% → 50% 얹으면 연 +113%·낙폭 −29%(되돌림 이익이 절반이면 연 +89%·−34%, "
            "0이면 연 +67%·−42%). 대신 폭락 당일 손실이 커진다(2021-05-19 하루 −17%)."],
    "groups": [*EXPLAIN["d15"]["groups"], {"when": "BTC가 24시간 4% 넘게 빠진 때만(위 묶음에 더해)", "keys": ["dip"]}],
    "sizing": [*EXPLAIN["d15"]["sizing"],
               "폭락 되돌림은 전략 가치의 50%를 10칸으로 나눠 한 칸 5%. 한 칸이 10달러는 되어야 하므로 운용 금액이 210달러쯤은 있어야 산다.",
               "PC가 꺼져 있으면 되돌림 진입·익절·72시간 정리가 켜질 때까지 멈춘다(놓친 신호는 건너뜀)."],
    "guard": _GUARD}

EXPLAIN["d15_dip_list"] = {
    "how": [*EXPLAIN["d15_dip"]["how"],
            "여기에 '원화 상장 숏'을 더 얹는다: 한 시간에 한 번 빗썸 새 상장을 확인한다. 새 상장이 없으면 전략6과 똑같다.",
            "왜: 해외 선물이 있던 코인은 원화 상장 뒤 30일 동안 BTC보다 평균 13.5% 처졌다(2020-07~2026-11, 206건). 바이낸스에서 전략6 연 +114%·낙폭 −29% → "
            "+175%·−28%(상장 숏 이익이 절반이면 +141%·−33%, 0이면 +112%·−38%). 하이퍼리퀴드에서 실제로 할 수 있던 40건(2024~26년)만 얹으면 연 +164% → +198%, "
            "낙폭 −14% → −16%다. 이익 대부분이 2025~26년이고 2026년은 6건뿐이었다."],
    "groups": [*EXPLAIN["d15_dip"]["groups"], {"when": "빗썸 원화 마켓에 새 코인이 올라온 다음 날부터 30일(위 묶음에 더해)", "keys": ["lst"]}],
    "sizing": [*EXPLAIN["d15_dip"]["sizing"],
               "상장 숏은 한 코인 전략 가치의 10% 또는 5%, 진입 금액 합 50%까지. 숏한 금액만큼 BTC를 롱하므로 포지션 합은 최대 100% 더 늘 수 있다.",
               "숏은 코인이 폭등하면 넣은 돈보다 많이 잃을 수 있다. 150% 손절은 1분마다 봇이 보고 내므로 PC가 꺼져 있으면 작동하지 않는다."],
    "guard": _GUARD}

EXPLAIN["d15_dip_list_chain"] = {
    "how": [*EXPLAIN["d15_dip_list"]["how"],
            "여기에 '온체인' 두 신호를 더 얹는다: 새 달러 유입(BTC 롱·숏)과 쓰임 증가(코인 롱숏). 하루 한 번 전략5 목표와 더해 한꺼번에 주문한다.",
            "왜: 두 신호는 기존 매매법과 거의 따로 움직였다. 하이퍼리퀴드 2024-02~2026-12에서 전략5에 얹으면 샤프 2.02 → 2.27, 연 +80% → +111%, "
            "낙폭 −24% → −21%(1,000달러 모의). 신호 약 90개를 시험해 고른 것이라 실제는 이보다 못할 수 있고, 달러 유입은 2025년에 손실(−6%)이었다."],
    "groups": [*EXPLAIN["d15_dip_list"]["groups"], {"when": "매일(위 묶음에 더해)", "keys": ["usd", "use"]}],
    "sizing": [*EXPLAIN["d15_dip_list"]["sizing"],
               "온체인 몫은 BTC 최대 ±30%, 코인 롱숏 합계 최대 50%. 코인 하나는 1~5%라 작은 계좌에서는 10달러가 모일 때까지 주문이 미뤄진다(300달러 모의에서도 효과는 남았다).",
               "자료는 이틀 전 것까지 쓴다. PC가 오래 꺼져 자료가 모자라면 온체인 몫만 줄거나 0이 되고 전략7은 그대로 돈다."],
    "guard": _GUARD}

PART_NAME = {"low": "저변동성 롱숏", "dip": "폭락 되돌림", "lst": "원화 상장 숏", "usd": "새 달러 유입", "use": "쓰임 증가"}


def explain(key: str) -> dict | None:
    """기본 전략의 투자 기준(화면용). 매매법마다 이름·설정·규칙."""
    e = EXPLAIN.get(key)
    if e is None:
        return None
    sp = {s.key: s for s in S.SPECS}
    groups = [{"when": g["when"], "parts": [{"key": k, "name": sp[k].name if k in sp else PART_NAME.get(k, k),
                                              "setting": PART_TEXT.get(k, ("", ""))[0], "rule": PART_TEXT.get(k, ("", ""))[1]}
                                             for k in g["keys"]]} for g in e["groups"]]
    return {"how": e["how"], "groups": groups, "sizing": e["sizing"], "guard": e["guard"]}


@contextmanager
def _capture():
    """실험실 전략이 run_weights에 넘기는 코인별 비중을 가로챈다(결과는 그대로 돌려준다)."""
    got: dict = {}
    real = S.run_weights

    def spy(data, w, *a, **kw):
        got["w"] = w
        return real(data, w, *a, **kw)
    with mock.patch.object(S, "run_weights", spy):
        yield got


def parts(ctx, keys=None) -> tuple[pd.DataFrame, dict[str, pd.DataFrame]]:
    """매매법별 하루 순수익 R(열 = 매매법)과 비중 W[매매법](행 = 날짜, 열 = 코인. 그날 종가에 정해 다음 날 들고 있을 비중).
    keys를 주면 그 매매법만 계산한다."""
    sp = {s.key: s for s in S.SPECS}
    R, W = {}, {}
    for k, p in PARTS.items():
        if keys is not None and k not in keys:
            continue
        with _capture() as got:
            res = sp[k].fn(ctx, **p)
        R[k] = res.net()
        W[k] = pd.DataFrame(got.get("w", {})).fillna(0.0)
    R = pd.DataFrame(R).fillna(0.0)
    idx = R.index
    W = {k: w.reindex(idx).ffill().fillna(0.0) for k, w in W.items()}
    return R, W


def _inv_vol(R: pd.DataFrame) -> pd.DataFrame:
    """날짜 t의 값 = t까지의 90일 흔들림(그날 종가에 비중을 정할 때 아는 값)."""
    v = R.rolling(90, min_periods=60).std()
    return (1 / v).replace([np.inf, -np.inf], np.nan)


def _mix(R, W, cols, iv) -> tuple[pd.Series, pd.DataFrame]:
    """cols 매매법을 같은 위험으로 섞은 하루 수익(t의 수익은 t−1에 정한 몫)과 날짜별 코인 비중."""
    ww = iv[cols].div(iv[cols].sum(axis=1), axis=0).fillna(0.0)
    ret = (R[cols] * ww.shift(1)).sum(axis=1)
    pos = sum(W[c].mul(ww[c], axis=0) for c in cols)
    return ret, pos


def _minvar_w(S: np.ndarray, cap: float = 1.0) -> np.ndarray:
    """롱만(몫 ≥ 0, 하나 ≤ cap) 최소 분산 몫. 몫이 음수로 나오는 매매법을 빼고 다시 풀기를 되풀이한 뒤 cap을 넘는 몫은 잘라 나눈다."""
    n = len(S)
    on = np.ones(n, bool)
    w = np.zeros(n)
    for _ in range(n):
        x = np.linalg.pinv(S[np.ix_(on, on)] + 1e-12 * np.eye(on.sum())) @ np.ones(on.sum())
        if (x >= 0).all() and x.sum() > 0:
            w[:] = 0
            w[on] = x / x.sum()
            break
        idx = np.where(on)[0]
        on[idx[np.argmin(x)]] = False
        if not on.any():
            break
    if w.sum() == 0:
        w = np.ones(n) / n
    for _ in range(20):
        over = w > cap + 1e-12
        if not over.any():
            break
        extra = (w[over] - cap).sum()
        w[over] = cap
        free = ~over & (w > 0)
        if not free.any():
            free = ~over
        w[free] += extra * (w[free] / w[free].sum() if w[free].sum() > 0 else 1 / free.sum())
    return w / w.sum()


def _mix_mv(R, W, cols, look=180, shrink=0.5, cap=0.5, every=7):
    """cols 매매법을 최소 분산 몫으로 섞는다(t의 몫은 t까지 아는 값, every일마다 다시 계산)."""
    Rc = R[cols]
    arr = Rc.to_numpy()
    rows = {}
    for i, t in enumerate(R.index):
        if i < 60 or i % every:
            continue
        X = arr[max(0, i - look):i + 1]
        X = X[np.isfinite(X).all(axis=1)]
        if len(X) < 60:
            continue
        S = np.cov(X.T)
        S = (1 - shrink) * S + shrink * np.diag(np.diag(S))
        rows[t] = _minvar_w(S, cap)
    ww = pd.DataFrame(rows, index=cols).T.reindex(R.index).ffill().fillna(1.0 / len(cols))
    ret = (Rc * ww.shift(1)).sum(axis=1)
    pos = sum(W[c].mul(ww[c], axis=0) for c in cols)
    return ret, pos, ww


def _vol_scale(ret: pd.Series) -> pd.Series:
    """날짜 t의 배수 = t까지 90일 흔들림으로 연 30%에 맞춤(3배까지)."""
    v = ret.rolling(90, min_periods=60).std() * math.sqrt(365)
    return (TARGET_VOL / v).clip(upper=MAX_GROSS).fillna(0.0)


def plan(key: str, R: pd.DataFrame, W: dict[str, pd.DataFrame], btc_close: pd.Series) -> dict:
    """전략 하나: 지난 하루 수익(배율 맞춘 뒤)과 날짜별 목표 비중."""
    iv = _inv_vol(R)
    if key == "regime":
        rt, pt = _mix(R, W, list(TREND), iv)
        rc, pc = _mix(R, W, list(CALM), iv)
        up = (btc_close > btc_close.rolling(REGIME_DAYS).mean()).reindex(R.index).fillna(False).astype(bool)
        ret = pd.Series(np.where(up.shift(1, fill_value=False), rt, rc), index=R.index)
        pos = pt.where(up, pc, axis=0)
        cols = list(TREND) if len(up) and up.iloc[-1] else list(CALM)
        mixw = iv[cols].iloc[-1] / iv[cols].iloc[-1].sum() if len(iv) else None
    elif key == "regime_mv":
        rt, pt, wt = _mix_mv(R, W, list(TREND), **MV)
        rc, pc, wc = _mix_mv(R, W, list(CALM), **MV)
        up = (btc_close > btc_close.rolling(REGIME_DAYS).mean()).reindex(R.index).fillna(False).astype(bool)
        ret = pd.Series(np.where(up.shift(1, fill_value=False), rt, rc), index=R.index)
        pos = pt.where(up, pc, axis=0)
        out = _finish(ret, pos)
        last = wt.iloc[-1] if len(up) and up.iloc[-1] else wc.iloc[-1]
        out["mix"] = {k: round(float(v), 3) for k, v in last.items()}
        if len(out["target"]):
            out["why"] = why({k: W[k].iloc[-1] * float(v) for k, v in last.items()}, out["target"].iloc[-1])
        return out
    elif key == "mom_long":
        ret, pos = R["xs_mom_long"], W["xs_mom_long"]
        cols = ["xs_mom_long"]
        mixw = pd.Series({"xs_mom_long": 1.0})
    elif key == "parity":
        ret, pos = _mix(R, W, list(PARTS), iv)
        cols = list(PARTS)
        mixw = iv[cols].iloc[-1] / iv[cols].iloc[-1].sum() if len(iv) else None
    else:
        raise KeyError(key)
    out = _finish(ret, pos)
    if mixw is not None and mixw.notna().all() and len(out["target"]):
        out["why"] = why({k: W[k].iloc[-1] * float(v) for k, v in mixw.items()}, out["target"].iloc[-1])
    last = iv[cols].iloc[-1] if len(iv) else pd.Series(dtype=float)
    out["mix"] = {k: round(float(v), 3) for k, v in (last / last.sum()).items()} if last.notna().all() and last.sum() else {}
    return out


PART_SHORT = {"tr_tsmom": "모멘텀", "tr_ma": "이평 교차", "pt_alligator": "앨리게이터", "xs_mom_long": "강한 코인",
              "xs_mom": "상대 강도", "sw_pullback": "추세 눌림목", "sw_ndown": "연속 하락", "fd_xs": "펀딩", "low": "저변동성", "dip": "폭락 되돌림", "lst": "상장 숏", "usd": "달러 유입", "use": "쓰임 증가"}


def why(contrib: dict, target: pd.Series, min_share: float = 0.1) -> dict:
    """코인별로 오늘 목표를 만든 매매법(화면 태그용). contrib[매매법] = 코인별 기여(그 매매법 비중 × 섞는 몫, 같은 날).
    목표와 같은 방향의 기여 중 10% 이상인 것만, 큰 순서로 [매매법, 롱 1/숏 −1, 몫]."""
    out = {}
    for c, t in target.items():
        if not t or not np.isfinite(t):
            continue
        sgn = 1 if t > 0 else -1
        got = {k: float(v.get(c, 0.0)) for k, v in contrib.items()}
        same = {k: v for k, v in got.items() if v * sgn > 1e-12}
        tot = sum(abs(v) for v in same.values())
        if not tot:
            continue
        out[c] = [[k, sgn, round(abs(v) / tot, 3)] for k, v in sorted(same.items(), key=lambda x: -abs(x[1]))
                  if abs(v) / tot >= min_share]
    return out


def _finish(ret: pd.Series, pos: pd.DataFrame) -> dict:
    """흔들림을 연 30%에 맞추고(3배까지) 코인 하나 1배·합계 3배로 자른다."""
    k = _vol_scale(ret)
    scaled = ret * k.shift(1)
    target = pos.mul(k, axis=0).clip(lower=-MAX_COIN, upper=MAX_COIN)
    gross = target.abs().sum(axis=1)
    over = (gross / MAX_GROSS).clip(lower=1.0)
    target = target.div(over, axis=0)
    return {"ret": scaled, "target": target}


def stats(r: pd.Series, since: str = "2023-10-01") -> dict:
    r = r.dropna()
    r = r[r.index >= pd.Timestamp(since, tz="UTC")]
    if len(r) < 30 or r.std() == 0:
        return {}
    eq = (1 + r).cumprod()
    return {"sharpe": round(float(r.mean() / r.std() * math.sqrt(365)), 2), "ann": round(float(r.mean() * 365), 3),
            "mdd": round(float((eq / eq.cummax() - 1).min()), 3), "from": f"{r.index[0]:%Y-%m-%d}",
            "years": {str(y): round(float(v), 3) for y, v in r.groupby(r.index.year).sum().items()},
            "last30": round(float(r.iloc[-30:].sum()), 3)}


def targets(selected, ctx) -> dict:
    """고른 전략들의 오늘 목표 비중(계좌 대비, 코인 = 하이퍼리퀴드 이름)과 전략별 지난 성적."""
    from .lab.hl_ctx import ALIAS
    selected = [k for k in selected if k in STRATS]
    R, W = parts(ctx)
    btc = ctx.bars("1d", ["BTC"])["BTC"]["close"]
    out, total = {}, None
    for key in STRATS:
        p = _d15(ctx, key in selected, key) if key in ("d15", *dip.KEYS) else plan(key, R, W, btc)
        if key in selected and key in chainflow.KEYS:
            p = chainflow.add(p, chainflow.today(R.index[-1]), ALIAS)
        out[key] = {"name": STRATS[key].name, "stats": stats(p["ret"])}
        if key in selected:
            t = p["target"].iloc[-1]
            total = t if total is None else total.add(t, fill_value=0.0)
    w = (total / len(selected)) if selected else pd.Series(dtype=float)
    w = w[w.abs() > 1e-6]
    up = bool(btc.iloc[-1] > btc.rolling(REGIME_DAYS).mean().iloc[-1])
    return {"asof": f"{R.index[-1]:%Y-%m-%d}", "weights": {ALIAS.get(c, c): round(float(v), 5) for c, v in w.items()},
            "strats": out, "btc_up": up}


# ---------------------------------------------------------------- 실험실 전략 그대로 채택
# 하루 한 번 목표 비중으로 맞출 수 있는 실험실 매매법(일봉 + 코인별 비중을 내는 것). 손절·익절 주문이 따로 필요한
# 매매법(sw_bracket, pt_inside, pt_pinbar, pt_nr7), 현물을 같이 사야 하는 차익(fd_carry, fd_carry_hl), 4시간 이하 봉
# 매매법은 이 방식(선물만, 하루 한 번)으로 돌릴 수 없어 뺀다.
LAB_OK = ("tr_tsmom", "tr_ma", "tr_donchian", "mr_rsi2", "mr_crash", "mr_xsrev", "sw_pullback", "sw_ndown", "sw_weekly",
          "pt_fractal", "pt_alligator", "pt_engulf", "fd_contra", "fd_xs", "xs_mom", "xs_mom_long")
WHY_NOT = {"sp_trend": "빗썸 같은 현물 거래소용(롱만·빚 없이)이라 지금 자동 투자(하이퍼리퀴드 선물)로는 돌리지 않습니다",
           "fd_carry": "현물을 같이 사야 하는 차익이라 선물만으로는 못 돌립니다",
           "fd_carry_hl": "현물을 같이 사야 하는 차익이라 선물만으로는 못 돌립니다",
           "sw_bracket": "손절·익절 주문이 매매법의 일부라 하루 한 번 맞추기로는 못 돌립니다",
           "pt_inside": "손절·익절 주문이 매매법의 일부라 하루 한 번 맞추기로는 못 돌립니다",
           "pt_pinbar": "손절·익절 주문이 매매법의 일부라 하루 한 번 맞추기로는 못 돌립니다",
           "pt_nr7": "손절·익절 주문이 매매법의 일부라 하루 한 번 맞추기로는 못 돌립니다"}


def why_not(key: str) -> str:
    """채택할 수 없는 이유(채택할 수 있으면 빈 글)."""
    if known(key):
        return ""
    if key in WHY_NOT:
        return WHY_NOT[key]
    sp = {s.key: s for s in S.SPECS}.get(key)
    if sp is not None and sp.tf != "1d":
        return f"{sp.tf} 봉 매매법이라 하루 한 번 맞추기로는 못 돌립니다(지금 운용 방식은 일봉만)"
    return "자동 투자로 돌릴 수 없는 매매법입니다"

def known(key: str) -> bool:
    return key in STRATS or key in LAB_OK


def _lab_rows() -> dict:
    from .lab import evaluate
    try:
        import json
        res = json.loads(evaluate.OUT.read_text(encoding="utf-8"))
        return {r["key"]: r for r in res.get("strategies", []) if r.get("ok")}
    except Exception:  # noqa: BLE001
        return {}


def info(key: str) -> dict:
    """화면에 보일 이름·설명."""
    if key in STRATS:
        s = STRATS[key]
        return {"name": s.name, "desc": s.desc, "lab": False}
    sp = {s.key: s for s in S.SPECS}.get(key)
    if sp is None:
        return {"name": key, "desc": "", "lab": True}
    row = _lab_rows().get(key, {})
    return {"name": "실험실 · " + sp.name, "desc": sp.summary + (f" (변형 {row['chosen']})" if row.get("chosen") else ""),
            "lab": True, "status": row.get("status")}


def lab_params(key: str) -> dict:
    """실험실이 고른 대표 변형(고르는 기간 성적으로 고름). 결과 파일이 없으면 첫 변형."""
    row = _lab_rows().get(key)
    if row and isinstance(row.get("params"), dict):
        return row["params"]
    return {s.key: s for s in S.SPECS}[key].grid[0]


def _add_ret(key: str, ret: pd.Series) -> pd.Series:
    """화면 성적: 전략5 하루 수익에 그 전략이 얹는 몫의 기록을 더한다."""
    if key in dip.KEYS:
        ret = dip.with_dip(ret)
    if key in listing.KEYS:
        ret = listing.with_listing(ret)
    return chainflow.with_chain(ret) if key in chainflow.KEYS else ret


def _d15(ctx, live: bool, key: str = "d15") -> dict:
    """전략5(perp_bot/dfinal.py). 실제로 고른 전략이면 수집 장애 검사를 켠다(장애면 예외 → 오늘 주문 안 함).
    고르지 않았으면 성적 표시용이라 실패해도 빈 결과.
    전략6은 목표가 전략5와 같고(되돌림 몫은 live.py가 매시간 더함) 성적에만 되돌림 기록을 더한다."""
    from . import dfinal
    try:
        p = dfinal.plan(ctx, guard=live)
    except dfinal.InputError:
        raise
    except Exception:  # noqa: BLE001
        if live:
            raise
        return {"ret": pd.Series(dtype=float), "target": pd.DataFrame()}
    ret = _add_ret(key, p["ret"])
    return {"ret": ret, "target": p["target"], "mix": p["mix"], "state": p.get("state"), "why": p.get("why", {})}


def plans(keys, ctx) -> dict:
    """여러 전략의 오늘 목표 비중(전략 가치 대비, 하이퍼리퀴드 이름)과 지난 성적. 고르지 않은 기본 전략의 성적도 같이.
    목표 비중은 봇이 받은 자료(ctx) 그대로, 화면 성적(stats)만 옛 펀딩까지 채운 자료로 따로 계산한다."""
    out = _plans(keys, ctx)
    _full_stats(out["strats"], keys, ctx)
    return out


def _full_stats(strats: dict, keys, ctx) -> None:
    """봇은 펀딩을 최근 400일치만 받아서, 펀딩이 있어야 코인을 고르는 전략5는 그 전 성적이 0으로 나온다.
    옛 펀딩을 채운 자료로 성적만 다시 계산해 바꾼다. 실패하면 원래 성적을 두고 주문 계산에는 영향을 주지 않는다."""
    if not hasattr(ctx, "full_fund"):
        return
    try:
        full = _plans(keys, ctx.full_fund(), guard=False)["strats"]
    except Exception as e:  # noqa: BLE001
        log.warning("전체 기간 성적 계산 실패(최근 자료 성적을 그대로 씀): %s", e)
        return
    for k, v in strats.items():
        if (full.get(k) or {}).get("stats"):
            v["stats"] = full[k]["stats"]


def _plans(keys, ctx, guard: bool = True) -> dict:
    from .lab.hl_ctx import ALIAS
    keys = [k for k in keys if known(k)]
    R, W = parts(ctx)
    btc = ctx.bars("1d", ["BTC"])["BTC"]["close"]
    sp = {s.key: s for s in S.SPECS}
    out, d5 = {}, None
    for key in list(STRATS) + [k for k in keys if k not in STRATS]:
        if key in ("d15", *dip.KEYS):
            if d5 is None:
                d5 = _d15(ctx, guard and any(k in keys for k in ("d15", *dip.KEYS)))
            p = {**d5, "ret": _add_ret(key, d5["ret"])}
            if key in chainflow.KEYS and guard and key in keys:      # 전략8: 온체인 몫을 더한 목표(화면 성적만 볼 때는 자료를 받지 않는다)
                got = chainflow.today(R.index[-1])
                p = {**chainflow.add(p, got, ALIAS), "chain_bad": got["bad"]}
        elif key in STRATS:
            p = plan(key, R, W, btc)
        else:
            with _capture() as got:
                res = sp[key].fn(ctx, **lab_params(key))
            r = res.net().reindex(R.index).fillna(0.0)
            w = pd.DataFrame(got.get("w", {})).fillna(0.0).reindex(R.index).ffill().fillna(0.0)
            p = _finish(r, w)
            p["why"] = {c: [[key, 1 if v > 0 else -1, 1.0]] for c, v in (p["target"].iloc[-1] if len(p["target"]) else pd.Series(dtype=float)).items() if v}
        t = p["target"].iloc[-1] if len(p["target"]) else pd.Series(dtype=float)
        t = t[(t != 0) & t.notna()]
        # 주문에 쓰는 비중은 반올림·작은 값 버리기 없이 그대로(화면 표시만 반올림) — 검증 코드도 같은 값을 쓴다
        out[key] = {**info(key), "stats": {k: v for k, v in stats(p["ret"]).items() if k != "last30" or key not in dip.KEYS}, "mix": p.get("mix", {}), "state": p.get("state"),
                    "why": {ALIAS.get(c, c): v for c, v in (p.get("why") or {}).items()},
                    "gross": round(float(t.abs().sum()), 3), **({"chain_bad": p["chain_bad"]} if p.get("chain_bad") else {}),
                    "weights": {ALIAS.get(c, c): float(v) for c, v in t.items()}}
    up = bool(btc.iloc[-1] > btc.rolling(REGIME_DAYS).mean().iloc[-1])
    return {"asof": f"{R.index[-1]:%Y-%m-%d}", "btc_up": up, "strats": out}
