"""실험실 전략을 하이퍼리퀴드 자료로 다시 돌리기 위한 데이터 묶음(모의투자 전 1단계).

strategies.Ctx와 같은 모양이라 전략 함수를 고치지 않고 그대로 넣어 돌린다.
- 일봉: data/lab/hl/candles/all_1d.pkl(2023-01부터, 하이퍼리퀴드 전 코인).
- 펀딩: 하이퍼리퀴드 1시간 펀딩(D.hl_funding 캐시).
- 'broad'는 바이낸스 검증과 같은 코인 40개 중 하이퍼리퀴드에 있는 것(이름이 바뀐 코인은 맞춰 준다).
  같은 코인·같은 규칙에서 거래소만 바꾸면 결과가 어떻게 달라지는지 보려는 것이다.
- 비용은 엔진의 바이낸스 기준(시장가 0.05% + 미끄러짐)을 그대로 쓴다. 하이퍼리퀴드 시장가는 0.045%라 약간 보수적이다.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import pandas as pd

from . import data as D
from .strategies import Ctx

CANDLES = D.ROOT / "hl" / "candles" / "all_1d.pkl"
PAST_FUND = Path(__file__).with_name("hl_funding_daily.csv.gz")   # 하이퍼리퀴드 공개 펀딩의 코인별 하루 합계(2023-05-12~2026-12-22)
ALIAS = {"MATIC": "POL", "PEPE": "kPEPE", "SHIB": "kSHIB", "BONK": "kBONK", "FLOKI": "kFLOKI"}


class HLCtx(Ctx):
    """하이퍼리퀴드 일봉·펀딩. 결과의 코인 이름은 바이낸스 이름(BTC, MATIC …)으로 돌려준다."""

    def __init__(self, candles: dict[str, pd.DataFrame] | None = None, refresh: bool = False, fund_days: int = 1400):
        """candles를 주지 않으면 코인별 캐시(D.hl_daily)를 쓴다. refresh=True면 새 봉·펀딩을 받아 온다(실제 운용)."""
        super().__init__(refresh=refresh)
        self._hl = candles
        self._days = {}
        self.fund_days = fund_days

    def _listed(self) -> set[str] | None:
        """하이퍼리퀴드에 있는(있었던) 코인 이름. 없는 코인을 매번 받으려다 시간을 쓰지 않게(실패하면 None = 다 시도)."""
        if not hasattr(self, "_names"):
            try:
                from .. import hl
                self._names = {a["name"] for a in hl._post({"type": "meta"})["universe"]}
            except Exception:  # noqa: BLE001
                self._names = None
        return self._names

    def _daily(self, name: str):
        if self._hl is not None:
            return self._hl.get(name)
        if self.refresh and name not in self._days and self._listed() is not None and name not in self._listed():
            self._days[name] = None
        if name not in self._days:
            df = D.hl_daily(name, refresh=self.refresh)
            self._days[name] = df if len(df) else None
        return self._days[name]

    def _name(self, s: str) -> str:
        return ALIAS.get(s, s)

    def bars(self, tf: str, u) -> dict[str, pd.DataFrame]:
        if tf != "1d":
            return {}            # 4시간 봉 규칙은 perp_bot backtest(하이퍼리퀴드 4시간 봉)로 따로 본다
        today = pd.Timestamp.now(tz="UTC").floor("D")
        out = {}
        for s in self.universe(u):
            df = self._daily(self._name(s))
            if df is None:
                continue
            df = df[df.index < today]                  # 아직 안 끝난 오늘 봉은 뺀다
            if len(df) >= 200:
                out[s] = df
        return out

    def fund(self, u) -> dict[str, pd.Series]:
        out = {}
        for s in self.universe(u):
            if s not in self._fund:
                p = D.ROOT / "hl" / f"{self._name(s)}_funding.pkl"
                if self.refresh or p.exists():
                    self._fund[s] = D.hl_funding(self._name(s), refresh=self.refresh, days=self.fund_days)
                else:
                    self._fund[s] = pd.Series(dtype=float)
            if len(self._fund[s]):
                out[s] = self._fund[s]
        return out

    def full_fund(self) -> "FullFundCtx":
        """화면 성적용: 실전 봇이 받은 펀딩(최근 400일) 앞에 저장소의 옛 하루 합계를 붙인 자료 묶음. 주문 계산에는 쓰지 않는다."""
        return FullFundCtx(self)


@lru_cache(maxsize=1)
def past_funding() -> pd.DataFrame:
    """코인(하이퍼리퀴드 이름)별 하루 펀딩 합계."""
    df = pd.read_csv(PAST_FUND, index_col=0)
    df.index = pd.to_datetime(df.index, utc=True)
    return df


class FullFundCtx:
    """HLCtx를 감싸 펀딩 앞부분만 채운다. 받은 자료의 첫날은 하루가 다 안 차 있을 수 있어 그날까지 옛 자료를 쓴다."""

    def __init__(self, ctx: HLCtx):
        self._ctx = ctx

    def bars(self, tf: str, u) -> dict[str, pd.DataFrame]:
        return self._ctx.bars(tf, u)

    def fund(self, u) -> dict[str, pd.Series]:
        out, past = {}, past_funding()
        for k, s in self._ctx.fund(u).items():
            name = ALIAS.get(k, k)
            if name in past.columns:
                old = past[name].dropna()
                day = s.index[0].floor("D")
                old = old[old.index <= day]
                if len(old):
                    s = pd.concat([old, s[s.index >= old.index[-1] + pd.Timedelta(days=1)]])
            out[k] = s
        return out

    def __getattr__(self, k):
        return getattr(self._ctx, k)
