"""스윙(며칠~몇 주) 매매 검증과 오늘의 후보. Hyperliquid 일봉, 롱·숏 모두, 4시간 추세 봇과 같은 계좌·같은 위험 한도.

결과를 보기 전에 시험할 규칙·숫자를 모두 아래에 고정해 두고, 전부 보고한다(좋은 것만 고르지 않는다).

- 코인: 4시간 추세 봇이 쓰는 BTC·ETH·SOL은 뺀 Hyperliquid 대형 알트 12개(2026-12 기준 거래량 상위이면서
  2023년 상반기부터 일봉이 있는 코인). 같은 계좌에서 한 코인을 두 전략이 동시에 잡으면 포지션이 합쳐져
  손절·정리가 엉키므로 코인을 나눈다. 지금 거래가 활발한 코인만 골랐으므로 결과가 실제보다 좋게 나올 수 있다(생존 편향).
- 기간: Hyperliquid 일봉이 있는 2022-11부터. 2024년까지 = 고르는 기간(IS), 2025년부터 = 평가 기간(OOS).
- 체결: 그날 종가(UTC 0시, 한국 오전 9시)로 판단 → 다음 날 시가 체결. 손절은 거래소에 미리 걸어 둔 주문처럼
  봉 안 고가·저가로 확인하고, 시가가 이미 넘었으면 시가(갭)로.
- 비용: 테이커 수수료 0.045% + 미끄러짐 0.05%(알트는 BTC보다 호가가 얇다) + 실제 펀딩비.
- 위험: 손절에 걸리면 잔고 2%(봇과 같다), 코인 하나 5배·전체 10배 상한, 하루 6% 손실이면 새 진입 금지,
  잔고 400달러에서 영구 정지 — 모두 config.BotConfig 그대로.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

from . import backtest, hl
from .config import BotConfig

log = logging.getLogger(__name__)

UNIVERSE = ("XRP", "DOGE", "BNB", "AAVE", "LINK", "SUI", "NEAR", "AVAX", "LTC", "UNI", "ADA", "ZEC")
MAJORS = ("BTC", "ETH", "SOL")          # 4시간 추세 봇 몫(참고 줄에서만 같이 돌린다)
SPLIT = pd.Timestamp("2025-01-01", tz="UTC")
SLIPPAGE = 0.0005


def base_config(coins=UNIVERSE) -> BotConfig:
    c = BotConfig.load()
    return replace(c, coins=tuple(coins), interval="1d", bars_per_day=1, slippage=SLIPPAGE)


def _atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.rolling(n, min_periods=n).mean()


def _rsi(close: pd.Series, n: int) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def _trend_x(close: pd.Series, horizons=(7, 14, 28), vol_window: int = 60) -> pd.Series:
    """대시보드·추세 봇과 같은 '추세 강도'(1·2·4주 수익률 ÷ 변동성의 평균), 일봉 기준."""
    lr = np.log(close).diff()
    vol = lr.rolling(vol_window, min_periods=int(vol_window * 0.8)).std()
    return sum((np.log(close) - np.log(close.shift(h))) / (vol * np.sqrt(h)) for h in horizons) / len(horizons)


def _age_days(p, row) -> float:
    try:
        return (pd.Timestamp(row.name) - pd.Timestamp(p.entry_time)).days
    except Exception:  # noqa: BLE001
        return 0


@dataclass(frozen=True)
class Rule:
    """규칙 하나. stop_atr·trail_atr은 BotConfig에 넣어 Sim의 손절·추적 손절이 그대로 쓴다."""
    key: str
    name: str
    stop_atr: float
    trail_atr: float

    def config(self, c: BotConfig) -> BotConfig:
        return replace(c, stop_atr=self.stop_atr, trail_atr=self.trail_atr)

    def warmup(self, c: BotConfig) -> int:
        return 120

    def indicators(self, df: pd.DataFrame, c: BotConfig) -> pd.DataFrame:
        close = df["close"]
        return pd.DataFrame({
            "close": close,
            "atr": _atr(df),
            "x": _trend_x(close),
            "ema20": close.ewm(span=20, adjust=False, min_periods=20).mean(),
            "ema50": close.ewm(span=50, adjust=False, min_periods=50).mean(),
            "ema100": close.ewm(span=100, adjust=False, min_periods=100).mean(),
            "hi20": df["high"].rolling(20).max().shift(1),     # 오늘을 뺀 지난 20일 최고가
            "lo20": df["low"].rolling(20).min().shift(1),
            "hi10": df["high"].rolling(10).max().shift(1),
            "lo10": df["low"].rolling(10).min().shift(1),
            "rsi3": _rsi(close, 3),
        })

    # 아래 두 함수는 규칙마다 다르다
    def entry_side(self, row: pd.Series, c: BotConfig) -> int:
        raise NotImplementedError

    def should_exit(self, side: int, row: pd.Series, c: BotConfig, p=None):
        raise NotImplementedError


def _ok(row, *keys) -> bool:
    return not any(pd.isna(row[k]) for k in keys)


class Breakout(Rule):
    """돌파형: 20일 신고가(신저가)를 종가로 넘고, 100일 평균 위(아래)일 때. 10일 반대쪽 채널을 깨면 정리."""

    def entry_side(self, row, c):
        if not _ok(row, "hi20", "lo20", "ema100", "atr"):
            return 0
        if row["close"] > row["hi20"] and row["close"] > row["ema100"]:
            return 1
        if c.allow_short and row["close"] < row["lo20"] and row["close"] < row["ema100"]:
            return -1
        return 0

    def should_exit(self, side, row, c, p=None):
        if not _ok(row, "hi10", "lo10"):
            return False
        if side > 0 and row["close"] < row["lo10"]:
            return "10일 저가 이탈"
        if side < 0 and row["close"] > row["hi10"]:
            return "10일 고가 돌파"
        return False


class Pullback(Rule):
    """눌림형: 추세 강도 > 0.5 이고 50일 평균 위인 상승 추세에서 3일 RSI가 20 아래로 눌리면 롱(숏은 반대).
    3일 RSI가 반대쪽(70 위 / 30 아래)으로 가거나 10일이 지나면 정리."""

    def entry_side(self, row, c):
        if not _ok(row, "x", "ema50", "rsi3", "atr"):
            return 0
        if row["x"] > 0.5 and row["close"] > row["ema50"] and row["rsi3"] < 20:
            return 1
        if c.allow_short and row["x"] < -0.5 and row["close"] < row["ema50"] and row["rsi3"] > 80:
            return -1
        return 0

    def should_exit(self, side, row, c, p=None):
        if pd.isna(row["rsi3"]):
            return False
        if side > 0 and row["rsi3"] > 70:
            return "반등 완료(RSI)"
        if side < 0 and row["rsi3"] < 30:
            return "반락 완료(RSI)"
        if p is not None and _age_days(p, row) >= 10:
            return "10일 경과"
        return False


class Trend(Rule):
    """추세형(기준선): 지금 4시간 봇과 같은 규칙을 일봉으로. 추세 강도 > 0.5 이고 100일 평균 위 → 롱,
    추세 강도가 0 아래로 가면 정리."""

    def entry_side(self, row, c):
        if not _ok(row, "x", "ema100", "atr"):
            return 0
        if row["x"] > 0.5 and row["close"] > row["ema100"]:
            return 1
        if c.allow_short and row["x"] < -0.5 and row["close"] < row["ema100"]:
            return -1
        return 0

    def should_exit(self, side, row, c, p=None):
        if pd.isna(row["x"]):
            return False
        if (side > 0 and row["x"] < 0) or (side < 0 and row["x"] > 0):
            return "추세 반전"
        return False


RULES = (
    Breakout("breakout", "돌파형(20일 신고가·신저가)", stop_atr=2.0, trail_atr=99.0),
    Pullback("pullback", "눌림형(추세 속 3일 RSI 과매도·과매수)", stop_atr=2.5, trail_atr=99.0),
    Trend("trend", "추세형(일봉, 지금 봇 규칙)", stop_atr=2.5, trail_atr=3.0),
)


# ---------------------------------------------------------------- 데이터
def load(coins=UNIVERSE, days: int = 1600, pause: float = 0.5) -> tuple[dict, dict]:
    data, fund = {}, {}
    for k in coins:
        data[k] = hl.candles(k, "1d", days=days)
        time.sleep(pause)
        try:
            fund[k] = hl.funding(k, days=days)
        except Exception as e:  # noqa: BLE001 - 펀딩비가 없으면 0으로(유리한 쪽) 계산하고 보고서에 적는다
            log.warning("%s 펀딩비 못 받음: %s", k, e)
        time.sleep(pause)
    return {k: v for k, v in data.items() if len(v)}, fund


# ---------------------------------------------------------------- 성적
def segment(sim, start=None, end=None) -> dict:
    """기간 하나의 성적(잔고 곡선은 그 기간 첫날을 1로)."""
    eq = pd.Series(sim.eq_hist).dropna()
    if start is not None:
        eq = eq[eq.index >= start]
    if end is not None:
        eq = eq[eq.index < end]
    if len(eq) < 2:
        return {}
    tr = pd.DataFrame(sim.trades)
    if len(tr):
        t = pd.to_datetime(tr["exit_time"], utc=True)
        tr = tr[(t >= eq.index[0]) & (t <= eq.index[-1])]
    days = max((eq.index[-1] - eq.index[0]).days, 1)
    ret = float(eq.iloc[-1] / eq.iloc[0] - 1)
    out = {"기간": f"{eq.index[0]:%Y-%m} ~ {eq.index[-1]:%Y-%m}", "수익": ret,
           "연환산": (1 + ret) ** (365 / days) - 1 if ret > -1 else -1.0,
           "최대낙폭": float((eq / eq.cummax() - 1).min()), "거래": len(tr)}
    if len(tr):
        win, loss = tr[tr["pnl"] > 0]["pnl"].sum(), -tr[tr["pnl"] <= 0]["pnl"].sum()
        out.update({"승률": float((tr["pnl"] > 0).mean()), "평균R": float(tr["r"].mean()),
                    "손익비": float(win / loss) if loss > 0 else float("inf"),
                    "롱$": float(tr[tr["side"] == "롱"]["pnl"].sum()), "숏$": float(tr[tr["side"] == "숏"]["pnl"].sum())})
    return out


def run_all(data: dict, fund: dict, majors: tuple[dict, dict] | None = None) -> list[dict]:
    rows = []
    base = base_config(tuple(data))
    variants = []
    for r in RULES:
        variants.append((r, r.name, r.config(base), data, fund))
        variants.append((r, r.name + " · 롱만", replace(r.config(base), allow_short=False), data, fund))
    if majors:
        mdata, mfund = majors
        alld, allf = {**data, **mdata}, {**fund, **mfund}
        for r in RULES:
            variants.append((r, r.name + " · BTC·ETH·SOL 포함(참고)", r.config(base_config(tuple(alld))), alld, allf))
    for r, name, c, d, f in variants:
        sim = backtest.run(d, f, c, strat=r)
        by_coin = pd.DataFrame(sim.trades).groupby("coin")["pnl"].sum().round(1).to_dict() if sim.trades else {}
        oos = fresh_oos(d, f, c, r)
        row = {"rule": r.key, "name": name, "all": segment(sim), "is": segment(sim, end=SPLIT),
               "oos": segment(oos, start=SPLIT), "oos_killed": oos.killed_at,
               "killed": sim.killed_at, "by_coin": by_coin}
        if by_coin and len(d) > 2:      # 가장 많이 번 코인 하나를 빼도 버티는지(한 코인 덕인지 확인)
            top = max(by_coin, key=by_coin.get)
            dd = {k: v for k, v in d.items() if k != top}
            cc = replace(c, coins=tuple(dd))
            wo = fresh_oos(dd, f, cc, r)
            row["without"] = (top, segment(backtest.run(dd, f, cc, strat=r), end=SPLIT),
                              segment(wo, start=SPLIT), wo.killed_at)
        rows.append(row)
    return rows


def fresh_oos(data: dict, fund: dict, c: BotConfig, r: Rule):
    """평가 기간(2025~)을 600$로 새로 시작해 따로 돌린다(앞 기간에 잔고 하한으로 멈춘 규칙도 평가되게).
    지표 계산용으로 그 앞 warmup일치만 붙여 주고, 첫 거래는 2025-01-01 이후에만 나온다."""
    w = r.warmup(c) + 1
    cut = {}
    for k, df in data.items():
        before = df[df.index < SPLIT].iloc[-w:]
        cut[k] = pd.concat([before, df[df.index >= SPLIT]])
    return backtest.run(cut, fund, c, strat=r)


def _pct(v) -> str:
    return "-" if v is None else f"{v * 100:+.1f}%"


def _seg(s: dict) -> str:
    if not s:
        return "기록 없음"
    t = (f"수익 {_pct(s['수익'])} (연 {_pct(s['연환산'])}) · 최대낙폭 {_pct(s['최대낙폭'])} · 거래 {s['거래']}")
    if s.get("거래"):
        pf = s["손익비"]
        t += (f" · 승률 {s['승률'] * 100:.0f}% · 평균 {s['평균R']:+.2f}R · 손익비 {'∞' if pf == float('inf') else f'{pf:.2f}'}"
              f" · 롱 {s['롱$']:+.0f}$ / 숏 {s['숏$']:+.0f}$")
    return t


def report(rows: list[dict], data: dict, fund: dict) -> str:
    first = min(df.index[0] for df in data.values())
    last = max(df.index[-1] for df in data.values())
    nf = sum(1 for k in data if len(fund.get(k, [])))
    out = [f"[스윙 검증 · Hyperliquid 일봉 · 롱/숏] 코인 {len(data)}개 {first:%Y-%m-%d} ~ {last:%Y-%m-%d} "
           f"(펀딩비 {nf}/{len(data)}개 반영)",
           f"고르는 기간(IS) ~2024년 / 평가 기간(OOS) 2025년~. 시작 잔고 600$, 손절 시 2%, 레버리지 상한 10배.",
           "주의: 지금 활발한 코인만 골라 실제보다 좋게 나올 수 있다(생존 편향). OOS가 진짜 성적이다.", ""]
    for r in rows:
        out.append(f"== {r['name']} ==")
        out.append(f"  전체: {_seg(r['all'])}")
        out.append(f"  IS  : {_seg(r['is'])}")
        out.append(f"  OOS : {_seg(r['oos'])}  ← 2025-01-01에 600$로 새로 시작")
        if r.get("oos_killed"):
            out.append(f"  ⚠️ OOS도 잔고 하한으로 운용 종료: {r['oos_killed'][:10]}")
        if r.get("without"):
            top, wi, wo, wk = r["without"]
            out.append(f"  {top} 빼면 IS: {_seg(wi)}")
            out.append(f"  {top} 빼면 OOS: {_seg(wo)}" + (f"  ⚠️ {wk[:10]} 잔고 하한으로 종료" if wk else ""))
        if r["killed"]:
            out.append(f"  ⚠️ 처음부터 돌리면 잔고 하한으로 운용 종료: {r['killed'][:10]}")
        if r["by_coin"]:
            pos = sum(1 for v in r["by_coin"].values() if v > 0)
            out.append(f"  코인별 손익$({pos}/{len(r['by_coin'])}개 플러스): "
                       + ", ".join(f"{k} {v:+.0f}" for k, v in sorted(r["by_coin"].items(), key=lambda kv: -kv[1])))
        out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------- 오늘의 후보(나만 보기)
def scan(data: dict, fund: dict, rules=RULES) -> list[dict]:
    """마지막 확정 일봉 기준, 규칙별로 내일 시가에 들어갈 후보와 손절가."""
    out = []
    for k, df in data.items():
        f = fund.get(k)
        fy = float(f.iloc[-24:].mean() * 24 * 365) if f is not None and len(f) else None   # 최근 하루 펀딩 연환산
        for r in rules:
            c = r.config(base_config(tuple(data)))
            ind = r.indicators(df, c)
            if len(ind) < r.warmup(c):
                continue
            row = ind.iloc[-1]
            side = r.entry_side(row, c)
            if not side:
                continue
            stop = row["close"] - side * c.stop_atr * row["atr"]
            out.append({"coin": k, "rule": r.name, "side": "롱" if side > 0 else "숏", "date": f"{ind.index[-1]:%Y-%m-%d}",
                        "close": float(row["close"]), "stop": float(stop),
                        "stop_pct": float(abs(row["close"] - stop) / row["close"]),
                        "x": None if pd.isna(row["x"]) else float(row["x"]), "funding_y": fy})
    return out


def scan_text(cands: list[dict], data: dict) -> str:
    last = max(df.index[-1] for df in data.values())
    lines = [f"[스윙 후보 · 나만 보기] {last:%Y-%m-%d} 일봉 마감 기준(한국 시간 오전 9시) · 참고용, 매매 지시 아님"]
    if not cands:
        lines.append("  오늘 조건에 맞는 코인 없음")
    for c in sorted(cands, key=lambda c: (c["rule"], c["coin"])):
        fy = "" if c["funding_y"] is None else f" · 펀딩 연 {c['funding_y'] * 100:+.0f}%"
        x = "" if c["x"] is None else f" · 추세 강도 {c['x']:+.2f}"
        lines.append(f"  {c['coin']} {c['side']} [{c['rule']}] 종가 {c['close']:,.4g} → 손절 {c['stop']:,.4g}"
                     f"(−{c['stop_pct'] * 100:.1f}%){x}{fy}")
    lines.append("손절 거리는 '이 가격에 닿으면 잔고의 2%를 잃는 크기'로 수량을 정할 때 쓴다.")
    return "\n".join(lines)
