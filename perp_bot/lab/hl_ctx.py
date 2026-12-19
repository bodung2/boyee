"""실험실 전략을 하이퍼리퀴드 자료로 다시 돌리기 위한 데이터 묶음(모의투자 전 1단계).

strategies.Ctx와 같은 모양이라 전략 함수를 고치지 않고 그대로 넣어 돌린다.
- 일봉: data/lab/hl/candles/all_1d.pkl(2023-01부터, 하이퍼리퀴드 전 코인).
- 펀딩: 하이퍼리퀴드 1시간 펀딩(D.hl_funding 캐시).
- 'broad'는 바이낸스 검증과 같은 코인 40개 중 하이퍼리퀴드에 있는 것(이름이 바뀐 코인은 맞춰 준다).
  같은 코인·같은 규칙에서 거래소만 바꾸면 결과가 어떻게 달라지는지 보려는 것이다.
- 비용은 엔진의 바이낸스 기준(시장가 0.05% + 미끄러짐)을 그대로 쓴다. 하이퍼리퀴드 시장가는 0.045%라 약간 보수적이다.
"""
from __future__ import annotations

import pandas as pd

from . import data as D
from .strategies import Ctx

CANDLES = D.ROOT / "hl" / "candles" / "all_1d.pkl"
ALIAS = {"MATIC": "POL", "PEPE": "kPEPE", "SHIB": "kSHIB", "BONK": "kBONK", "FLOKI": "kFLOKI"}


class HLCtx(Ctx):
    """하이퍼리퀴드 일봉·펀딩. 결과의 코인 이름은 바이낸스 이름(BTC, MATIC …)으로 돌려준다."""

    def __init__(self, candles: dict[str, pd.DataFrame] | None = None):
        super().__init__(refresh=False)
        self._hl = candles if candles is not None else pd.read_pickle(CANDLES)

    def _name(self, s: str) -> str:
        return ALIAS.get(s, s)

    def bars(self, tf: str, u) -> dict[str, pd.DataFrame]:
        if tf != "1d":
            return {}            # 4시간 봉 규칙은 perp_bot backtest(하이퍼리퀴드 4시간 봉)로 따로 본다
        today = pd.Timestamp.now(tz="UTC").floor("D")
        out = {}
        for s in self.universe(u):
            df = self._hl.get(self._name(s))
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
                self._fund[s] = D.hl_funding(self._name(s), refresh=False) if p.exists() else pd.Series(dtype=float)
            if len(self._fund[s]):
                out[s] = self._fund[s]
        return out
