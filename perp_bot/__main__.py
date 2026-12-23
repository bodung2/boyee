"""사용법:
  python -m perp_bot backtest            Hyperliquid 4시간 봉(약 2.5년)으로 백테스트, 위험 설정별 비교
  python -m perp_bot control [--loop] [--do pause|resume|closeall|risk50|"strategies regime,mom_long"]
                                          봇 조작(웹앱 🤖 탭·텔레그램 명령 받기). --loop가 전략 운용도 하루 한 번 맞춘다
  python -m perp_bot live [--plan|--status|--unkill]  전략 운용(하루 한 번 목표 비중, 실거래는 .env PERP_LIVE=1일 때만)
  python -m perp_bot paper [--notify]    모의 운용 한 번(새로 확정된 봉 처리). 예약 작업이 4시간마다 실행
  python -m perp_bot status              모의 운용 상태
  python -m perp_bot research            Yahoo 일봉(2014~)으로 여러 매매 방법론 비교(IS ~2020 / OOS 2021~)
  python -m perp_bot xsmom               여러 코인 중 강한 코인을 고르는 종목 선정형 모멘텀 검증(현물)
  python -m perp_bot bithumb             같은 검증을 빗썸 원화 마켓 코인 전체로
  python -m perp_bot intraday            빗썸 1시간 봉 차트 매매 검증(돌파·과매도·볼린저·급락 반등·시간대)
  python -m perp_bot volume              빗썸 전체 코인 거래량 신호 사건 분석(거래량↑ 가격 그대로 → 이후 수익?)
  python -m perp_bot shortside           빗썸 거래량 신호로 Hyperliquid 숏을 쳤다면(맨숏·손절·BTC 헤지)
  python -m perp_bot swing               스윙(일봉, 롱·숏) 규칙 3개 검증: 돌파·눌림·추세(IS ~2024 / OOS 2025~)
  python -m perp_bot swing-scan [--notify]  오늘의 스윙 후보(나만 보기, 텔레그램으로도)
  python -m perp_bot gapwatch collect|report [--notify]  표시가격 틈 수집기(주문 없음, 기록만 7일 → 결과 텔레그램)
  python -m perp_bot lab [--notify] [--offline] [--only 키,키]  전략 실험실: 매매법 30여 개를 같은 비용·규칙으로
                                          다시 검증해 결과 파일에 쌓는다(대시보드 '전략 실험실' 탭). 예약 작업이 매주 실행

실제 주문은 전략 운용(perp_bot/live.py)에만 있고, .env에 PERP_LIVE=1·HL_ACCOUNT_ADDRESS·HL_API_PRIVATE_KEY(API 지갑)가
모두 있을 때만 보낸다. 없으면 연습 장부로만 움직인다. 4시간 추세 봇(paper)은 모의투자 그대로.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from dataclasses import replace

import pandas as pd

from naver_autopost.config import ROOT, _load_dotenv
from naver_autopost.notify import send_text

from . import backtest, hl, paper
from .config import BotConfig

STATE = ROOT / "data" / "perp" / "paper_state.json"


def _fmt(m: dict) -> str:
    out = []
    for k, v in m.items():
        if isinstance(v, float) and k in ("총수익", "연환산", "최대낙폭", "승률", "최악의 달"):
            out.append(f"{k} {v * 100:+.1f}%")
        elif isinstance(v, float):
            out.append(f"{k} {v:.2f}")
        else:
            out.append(f"{k} {v}")
    return " · ".join(out)


def cmd_live(args) -> int:
    import json as _json

    from . import live, multi
    from .lab.hl_ctx import HLCtx
    st = live.load_state()
    if args.plan:
        plan = multi.targets(st.get("selected", []), HLCtx(refresh=True, fund_days=400))
        print(f"기준일 {plan['asof']} · {'BTC 상승장' if plan['btc_up'] else 'BTC 하락장'} · 고른 전략 {st.get('selected')}")
        for k, v in plan["strats"].items():
            print(f"  {v['name']}: {_json.dumps(v['stats'], ensure_ascii=False)}")
        w = sorted(plan["weights"].items(), key=lambda x: -abs(x[1]))
        print(f"목표 비중(계좌 대비, 합계 {sum(abs(x) for _, x in w):.2f}배):")
        for cn, x in w:
            print(f"  {cn:6s} {x:+.3f}")
        return 0
    if args.unkill:
        if not st.get("killed"):
            print("멈춘 상태가 아닙니다.")
            return 0
        if input("잔고 하한으로 멈춘 전략 운용을 다시 풉니다. 처음 잔고를 지금 잔고로 다시 잡습니다. 계속하려면 '풀기' 입력: ") != "풀기":
            return 1
        st.pop("killed", None)
        st.pop("start_equity", None)
        live.save_state(st)
        print("풀었습니다. 다음 다시 맞추기부터 운용합니다.")
        return 0
    print(_json.dumps(live.status(st, live.broker()), ensure_ascii=False, indent=1))
    return 0


def cmd_backtest(c: BotConfig) -> int:
    data = {k: hl.candles(k, c.interval, days=900) for k in c.coins}
    fund = {}
    for k in c.coins:
        try:
            fund[k] = hl.funding(k, days=900)
        except Exception as e:
            logging.warning("%s 펀딩비 못 받음(0으로 계산): %s", k, e)
    for k, df in data.items():
        print(f"{k}: {len(df)}개 봉 {df.index[0]:%Y-%m-%d} ~ {df.index[-1]:%Y-%m-%d}, 펀딩 {len(fund.get(k, []))}건")
    variants = [
        ("기본: 손실 1%/거래, 최대 10배, 진입 0.5", c),
        ("예전 기본: 손실 2%/거래", replace(c, risk_per_trade=0.02)),
        ("롱만", replace(c, allow_short=False)),
        ("진입 기준 0(약한 추세도 진입)", replace(c, entry_x=0.0)),
        ("공격: 손실 5%/거래(비교용·사용 금지)", replace(c, risk_per_trade=0.05)),
    ]
    for name, vc in variants:
        sim = backtest.run(data, fund, vc)
        print(f"\n== {name} ==\n  " + _fmt(backtest.metrics(sim, vc)))
    sim = backtest.run(data, fund, c)
    print("\n== 기본 설정 최근 거래 10건 ==")
    for t in sim.trades[-10:]:
        print(f"  {t['coin']} {t['side']} {t['entry_time'][:13]} → {t['exit_time'][:13]} "
              f"{t['entry']:,.2f} → {t['exit']:,.2f} {t['pnl']:+.2f}$ ({t['r']:+.2f}R, {t['lev']:.1f}배) {t['reason']}")
    return 0


def cmd_research(c: BotConfig) -> int:
    from . import research

    data = research.load_daily()
    for k, df in data.items():
        print(f"{k}: 일봉 {len(df)}개 {df.index[0]:%Y-%m-%d} ~ {df.index[-1]:%Y-%m-%d}")
    fund = {}
    for k in c.coins:
        time.sleep(3)  # 연달아 요청하면 429(요청 과다)가 난다
        try:
            fund[k] = hl.funding(k, days=900)
        except Exception as e:
            logging.warning("%s 펀딩비 못 받음: %s", k, e)
    print(research.report(research.run_all(data), research.funding_carry(fund)))
    return 0


def cmd_xsmom() -> int:
    from . import xsmom

    close, dvol, missing = xsmom.load()
    print(f"기간 {close.index[0]:%Y-%m-%d} ~ {close.index[-1]:%Y-%m-%d}")
    rows = xsmom.run_all(close, dvol)
    print(xsmom.report(rows, list(close.columns), missing, xsmom.ended_early(close)))
    return 0


def cmd_bithumb() -> int:
    from . import bithumb, xsmom

    close, dvol, missing = bithumb.load()
    print(f"빗썸 원화 마켓 {close.shape[1]}개 코인, {close.index[0]:%Y-%m-%d} ~ {close.index[-1]:%Y-%m-%d}")
    first = close.apply(lambda s: s.first_valid_index())
    if close["BTC"].first_valid_index() > pd.Timestamp("2019-01-01"):
        print("경고: BTC 기록이 2019년 이후부터라 IS(~2020) 검증이 불가능하다. 아래 결과는 믿지 말 것.")
    print("상장 시점별 코인 수: " + ", ".join(f"{y}년 {n}개" for y, n in first.dt.year.value_counts().sort_index().items()))
    rows = xsmom.run_all(close, dvol)
    print(xsmom.report(rows, list(close.columns), missing, xsmom.ended_early(close),
                       title="[빗썸 원화 마켓 · 종목 선정형 모멘텀] 현물·레버리지 없음. IS = ~2020년, OOS = 2021년~\n"
                             "주의: 지금 상장된 코인만 있음(상장폐지 코인 빠짐) → 실제보다 좋게 나온다"))
    return 0


def cmd_intraday() -> int:
    from . import intraday

    data = intraday.load()
    for k, df in data.items():
        if len(df):
            print(f"{k}: 1시간 봉 {len(df)}개 {df.index[0]:%Y-%m-%d %H시} ~ {df.index[-1]:%Y-%m-%d %H시}")
        else:
            print(f"{k}: 데이터 없음")
    data = {k: v for k, v in data.items() if len(v)}
    rows, cut = intraday.run_all(data)
    print(intraday.report(rows, cut, data))
    return 0


def cmd_volume() -> int:
    from . import volume

    data = volume.load()
    print(volume.report(volume.run_all(data), data))
    return 0


def cmd_shortside() -> int:
    from . import shortside, volume

    data = volume.load()
    ev, _ = volume.events(volume.panel(data))
    names = shortside.hl_names()
    mapping = shortside.match(data.keys(), names)
    since = pd.Timestamp("2023-01-01")
    need = {"BTC"} | {c for key in shortside.SIGNALS.values() for c in ev[key].columns
                      if ev[key].loc[ev[key].index >= since, c].any()}
    use = {k: v for k, v in mapping.items() if k in need}
    print(f"빗썸 {len(data)}개 코인 중 Hyperliquid에도 있는 코인 {len(mapping)}개, 그중 신호가 있는 코인 {len(use)}개")
    hld = shortside.load_hl(use)
    if "BTC" not in hld:
        print("BTC 일봉을 못 받아 중단")
        return 1
    rows, mid = shortside.run(ev, hld, hld["BTC"], use)
    print(shortside.report(rows, mid, use, hld))
    return 0


def cmd_swing() -> int:
    from . import swing

    data, fund = swing.load()
    majors = swing.load(swing.MAJORS)
    print(swing.report(swing.run_all(data, fund, majors), data, fund))
    return 0


def cmd_swing_scan(notify: bool) -> int:
    from . import swing

    data, fund = swing.load(days=200, pause=0.3)
    text = swing.scan_text(swing.scan(data, fund), data)
    print(text)
    if notify:
        send_text(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip(), text)
    return 0


def cmd_lab(notify: bool, offline: bool, only: str | None, out: str | None) -> int:
    from pathlib import Path

    from .lab import evaluate, strategies

    res = evaluate.run(strategies.Ctx(refresh=not offline), only=only.split(",") if only else None)
    path = evaluate.save(res, Path(out) if out else evaluate.OUT)
    text = evaluate.summary_text(res)
    print(text)
    print(f"저장: {path}")
    if notify:
        send_text(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip(), text)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="perp_bot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("backtest")
    p = sub.add_parser("paper")
    p.add_argument("--notify", action="store_true")
    sub.add_parser("status")
    ct = sub.add_parser("control")
    ct.add_argument("--loop", action="store_true", help="계속 돌며 1분마다 명령 확인·상태 올리기")
    ct.add_argument("--minutes", type=float, default=58, help="--loop로 몇 분 돌지(기본 58, 예약 작업이 매시간 다시 띄움)")
    ct.add_argument("--do", dest="do", help="이 PC에서 바로 명령(pause·resume·closeall·risk50 등)")
    lv = sub.add_parser("live")
    lv.add_argument("--plan", action="store_true", help="오늘 목표 비중·전략별 지난 성적만 보기(주문 안 함)")
    lv.add_argument("--status", action="store_true", help="잔고·포지션·모드")
    lv.add_argument("--unkill", action="store_true", help="잔고 하한으로 멈춘 것을 손으로 풀기(처음 잔고를 지금 잔고로)")
    sub.add_parser("research")
    sub.add_parser("xsmom")
    sub.add_parser("bithumb")
    sub.add_parser("intraday")
    sub.add_parser("volume")
    sub.add_parser("shortside")
    sub.add_parser("swing")
    sc = sub.add_parser("swing-scan")
    sc.add_argument("--notify", action="store_true")
    gw = sub.add_parser("gapwatch")
    gw.add_argument("what", choices=["collect", "report"])
    gw.add_argument("--minutes", type=float, default=58)
    gw.add_argument("--notify", action="store_true")
    lb = sub.add_parser("lab")
    lb.add_argument("--notify", action="store_true", help="판정이 바뀐 것·요약을 텔레그램으로")
    lb.add_argument("--offline", action="store_true", help="받아 둔 데이터(data/lab)로만 계산")
    lb.add_argument("--only", help="이 매매법만(쉼표로 구분한 키)")
    lb.add_argument("--out", help="결과 파일 경로(기본: data/lab/results.json)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _load_dotenv(ROOT / ".env")
    c = BotConfig.load()

    if args.cmd == "backtest":
        return cmd_backtest(c)
    if args.cmd == "research":
        return cmd_research(c)
    if args.cmd == "xsmom":
        return cmd_xsmom()
    if args.cmd == "bithumb":
        return cmd_bithumb()
    if args.cmd == "intraday":
        return cmd_intraday()
    if args.cmd == "volume":
        return cmd_volume()
    if args.cmd == "shortside":
        return cmd_shortside()
    if args.cmd == "swing":
        return cmd_swing()
    if args.cmd == "swing-scan":
        return cmd_swing_scan(args.notify)
    if args.cmd == "gapwatch":
        from . import gapwatch

        tg = (lambda t: send_text(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip(), t)) \
            if args.notify else None
        if args.what == "collect":
            return gapwatch.collect(args.minutes, notify=tg)
        text = gapwatch.report()
        print(text)
        if tg:
            tg(text)
        return 0
    if args.cmd == "lab":
        return cmd_lab(args.notify, args.offline, args.only, args.out)
    if args.cmd == "control":
        from . import control
        notify = (lambda t: send_text(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
                                      os.environ.get("TELEGRAM_CHAT_ID", "").strip(), t))
        if args.loop:
            return control.loop(STATE, c, minutes=args.minutes, notify=notify)
        if args.do:
            cmd = control.parse_text(args.do.replace("risk", "risk ").replace("  ", " "))
            if not cmd:
                print(control.HELP)
                return 1
            st = control.load_state()
            broker = None
            if cmd.get("type") == "closeall":
                from . import live as lv_
                broker = lv_.broker()
            for _, msg in control.handle([dict(cmd, **{"from": "PC"})], st, STATE, c, broker=broker):
                if msg:
                    print(msg)
            control.save_state(st)
        print(control.status_line(control.status(control.load_state(), STATE, c)))
        return 0
    if args.cmd == "live":
        return cmd_live(args)
    if args.cmd == "status":
        sim = paper.load(STATE, c)
        try:
            prices = {k: float(v) for k, v in hl._post({"type": "allMids"}).items() if k in c.coins}
        except Exception:
            prices = None
        print(paper.status_text(sim, prices, c))
        return 0
    from . import control
    st = control.load_state()
    with control.state_lock():
        sim, msgs = paper.tick(STATE, control.effective(c, st), allow_entries=control.allow_entries(st))
    if st["mode"] != "run" or st["risk"] < 1:
        msgs = [f"(조작판: {control.MODES[st['mode']]}, 위험 {st['risk'] * 100:.0f}%)"] + msgs if msgs else msgs
    text = "\n".join(msgs) if msgs else "새 봉 처리, 변동 없음"
    summary = text + "\n" + paper.status_text(sim, None, c)
    print(summary)
    if args.notify and msgs:
        send_text(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
                  "[모의] " + summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
