"""전략8의 '온체인' 몫(검증: docs/STRATEGY_FINDINGS.md 5-24·5-25).

하루 한 번 전략5 목표 비중에 더한다(따로 주문하거나 장부를 두지 않는다). 두 신호 모두 이틀 전 자료까지만 쓴다.
- 새 달러 유입: 거래소로 순유입된 USDT·USDC 7일 + USDC 순발행 7일의 1년 안 순위 평균 s(0~1) → BTC에 (2s − 1) × 30%.
- 쓰임 증가: 체인 코인은 탈중앙 거래대금, 이더리움 토큰은 활성 주소의 7일/30일 증가 순위. 위 20% 롱·아래 20% 숏(합계 50%), 7일에 나눠 갈아타기.
  대상은 하이퍼리퀴드에 상장된 지 30일이 넘고 20일 평균 거래대금이 100만 달러를 넘는 코인.
자료: 이더리움 원본 전송(AWS 공개, 하루 약 75MB, 전날치가 UTC 04시쯤), DefiLlama 체인별 거래대금, 하이퍼리퀴드 일봉.
옛 기록은 저장소의 lab/chain_seed.csv.gz, 그 뒤는 봇이 받아 data/perp/chain에 남긴다. 밀린 날은 뒤에서 최근 것부터 하나씩 받는다.
자료가 며칠 밀리면 있는 날로 계산하고, 7일 중 3일 넘게 없으면 그 몫만 0으로 두고 알린다. 온체인 자료 때문에 전략5 주문이 막히는 일은 없다.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

KEYS = ("d15_dip_list_chain",)
BTC_W, USE_W = 0.30, 0.50
FRAC, HOLD, MIN_N, LIQ_MIN, AGE = 0.20, 7, 10, 1e6, 30
LAB = Path(__file__).with_name("lab")
PAST, SEED, MAP = LAB / "chain_daily.csv", LAB / "chain_seed.csv.gz", LAB / "chain_map.json"
STORE = Path(__file__).resolve().parents[1] / "data" / "perp" / "chain"
LLAMA = "https://api.llama.fi/overview/dexs/{}?excludeTotalDataChart=false&excludeTotalDataChartBreakdown=true"
WAIT = (240, 90, 180)            # 하루 맞추기가 원본 전송·DefiLlama·일봉을 기다리는 최대 초(넘으면 있는 자료로). 1분 손절 확인이 오래 밀리지 않게
READY_H = 29                     # 어떤 날 자료는 그날 0시에서 이만큼 지나야 받는다(다음 날 05시 UTC)
_GET = threading.Lock()          # 원본 전송은 한 번에 하루씩만 받는다(기억 공간)
_FAIL: dict[str, float] = {}
_CACHE: dict = {}
_worker: threading.Thread | None = None


def past_daily() -> pd.Series:
    """이 몫의 하루 수익(전략 가치 대비, 하이퍼리퀴드 실제 가격·펀딩, 비용 뺀 값). 화면 성적용."""
    s = pd.read_csv(PAST, index_col=0).iloc[:, 0]
    s.index = pd.to_datetime(s.index, utc=True)
    return s


def with_chain(ret: pd.Series) -> pd.Series:
    if not len(ret):
        return ret
    d = past_daily()
    ret = ret[ret.index <= d.index[-1]]
    return ret + d.reindex(ret.index).fillna(0.0)


# ---------------------------------------------------------------- 계산(검증과 같은 식)
def _grow(x: pd.DataFrame, a: int = 7, b: int = 30) -> pd.DataFrame:
    x = x.where(x > 0)
    return np.log(x.rolling(a, min_periods=a // 2).mean() / x.rolling(b, min_periods=b // 2).mean())


def dollar(e: pd.DataFrame, n: int = 7, look: int = 365) -> pd.Series:
    """e: 하루 in·out(USDT+USDC 거래소 입금·출금), new(USDC 발행 − 소각). 단위는 같기만 하면 된다."""
    def roll(s):                                     # 빠진 날이 있으면 있는 날 평균으로 채운 셈
        return s.rolling(n, min_periods=5).mean() * n
    g = (e["in"] + e["out"]).rolling(90, min_periods=45).mean()

    def rank(s):
        return s.rolling(look, min_periods=250).rank(pct=True)
    return (rank(roll(e["in"] - e["out"]) / g) + rank(roll(e["new"]) / g)) / 2


def score(dex: pd.DataFrame, ad: pd.DataFrame, ok: pd.DataFrame) -> pd.DataFrame:
    """코인별 쓰임 증가 순위(0~1)."""
    R = []
    for s in (_grow(dex), _grow(ad).where(ad.rolling(30, min_periods=15).mean() > 50)):
        R.append(s.reindex(ok.index).reindex(columns=ok.columns).where(ok).rank(axis=1, pct=True))
    return pd.concat(R).groupby(level=0).mean().reindex(ok.index)


def usage(s: pd.DataFrame) -> pd.DataFrame:
    """날짜 t까지의 순위 → t+1일 마감에 들고 있을 비중(롱 합 0.5, 숏 합 0.5). 마지막 7일 평균."""
    n, k = s.count(axis=1), s.rank(axis=1, pct=True)
    up, dn = (k > 1 - FRAC).astype(float), (k <= FRAC).astype(float)
    w = (up.div(up.sum(axis=1), axis=0) - dn.div(dn.sum(axis=1), axis=0)).where(n >= MIN_N, 0.0).fillna(0.0) * .5
    return w.rolling(HOLD, min_periods=HOLD).mean()


def eligible(close: pd.DataFrame, usd: pd.DataFrame) -> pd.DataFrame:
    return (usd.rolling(20).mean() > LIQ_MIN) & close.shift(AGE).notna() & close.notna()


# ---------------------------------------------------------------- 자료
def _map() -> dict:
    return json.loads(MAP.read_text(encoding="utf-8"))


def _save(p: Path, x) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    t = p.with_suffix(f".{threading.get_ident()}.tmp")
    t.write_text(json.dumps(x), encoding="utf-8")
    t.replace(p)


def _days() -> tuple[pd.DataFrame, pd.DataFrame]:
    """(달러 하루치 in·out·new, 코인별 활성 주소). 저장소의 옛 기록 + 봇이 받은 날."""
    x = pd.read_csv(SEED, index_col=0)
    x.index = pd.to_datetime(x.index, utc=True)
    new = {}
    for p in sorted((STORE / "eth").glob("20*.json")):
        t = pd.Timestamp(p.stem, tz="UTC")
        if t not in x.index:
            try:
                new[t] = json.loads(p.read_text(encoding="utf-8"))
            except ValueError:
                p.unlink(missing_ok=True)            # 쓰다 끊긴 파일: 다시 받는다
    if new:
        x = pd.concat([x, pd.DataFrame(new).T.astype(float)]).sort_index()
    x = x.reindex(pd.date_range(x.index[0], x.index[-1]))
    return x[["in", "out", "new"]], x.drop(columns=["in", "out", "new"])


def missing(t: datetime) -> list[str]:
    """받을 수 있는데 아직 없는 날, 최근 것부터."""
    last = pd.Timestamp(t - timedelta(hours=READY_H)).floor("D")
    first = pd.Timestamp(pd.read_csv(SEED, usecols=[0]).iloc[-1, 0], tz="UTC") + pd.Timedelta(days=1)
    have = {p.stem for p in (STORE / "eth").glob("20*.json")}
    return [d for d in (f"{x:%Y-%m-%d}" for x in pd.date_range(first, last)[::-1]) if d not in have]


def get_day(d: str) -> bool:
    """이더리움 원본 전송 하루치를 받아 요약만 남긴다."""
    from .lab import eth_flow as E
    with _GET:
        p = STORE / "eth" / f"{d}.json"
        if p.exists():
            return True
        if _FAIL.get(d, 0) > time.time():
            return False
        try:
            n = E.fetch(d, _map()["tokens"])
            usd = n.reindex(["USDT", "USDC"]).fillna(0.0)
            if usd["tx"].min() < 1000:
                raise ValueError("전송 기록이 너무 적음")
            out = {"in": usd["in_sum"].sum() / 1e12, "out": usd["out_sum"].sum() / 1e12, "new": (usd["mint"] - usd["burn"])["USDC"] / 1e12}
            a = (n["snd"] + n["rcv"]).drop(["USDT", "USDC"], errors="ignore")
            _save(p, {k: float(v) for k, v in {**out, **a.to_dict()}.items()})
            return True
        except Exception as e:  # noqa: BLE001
            _FAIL[d] = time.time() + 3600
            log.warning("온체인 %s 자료 받기 실패(1시간 뒤 다시): %s", d, e)
            return False


def start(t: datetime) -> None:
    """밀린 날을 뒤에서 받는다(1분 손절 확인을 늦추지 않게 따로 돈다). 이미 돌고 있거나 받을 것이 없으면 아무 일도 안 한다."""
    global _worker
    hour = t.replace(minute=0, second=0, microsecond=0)
    if (_worker is not None and _worker.is_alive()) or _CACHE.get("tried") == hour:
        return
    _CACHE["tried"] = hour

    def run():
        try:
            for d in missing(t):
                get_day(d)
        except Exception as e:  # noqa: BLE001
            log.warning("온체인 자료 받기 멈춤(다음 시간에 다시): %s", e)
    _worker = threading.Thread(target=run, daemon=True, name="chainflow")
    _worker.start()


def _dex(day: pd.Timestamp) -> tuple[pd.DataFrame, int]:
    """체인 코인별 탈중앙 거래대금(최근 90일)과 이번에 받은 체인 수. 못 받은 체인은 지난번에 받아 둔 값을 쓴다."""
    import requests
    chains, p = _map()["chains"], STORE / "dex.json"
    try:
        old = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}

    end = time.time() + WAIT[1]

    def one(c):
        err = "시간이 모자람"
        for i in range(3):
            if time.time() > end:
                break
            try:
                r = requests.get(LLAMA.format(quote(c)), timeout=15)
                r.raise_for_status()
                return c, {f"{pd.Timestamp(int(a), unit='s'):%Y-%m-%d}": float(v or 0) for a, v in r.json()["totalDataChart"][-95:]}
            except Exception as e:  # noqa: BLE001
                err = str(e)
                time.sleep(2 * (i + 1))
        log.warning("DefiLlama %s 실패: %s", c, err)
        return c, None
    with ThreadPoolExecutor(5) as ex:
        got = {c: x for c, x in ex.map(one, chains) if x}
    keep = {c: {**old.get(c, {}), **{d: v for d, v in got.get(c, {}).items() if d <= f"{day:%Y-%m-%d}"}} for c in chains}
    lo = f"{day - pd.Timedelta(days=95):%Y-%m-%d}"
    keep = {c: {d: v for d, v in x.items() if d >= lo} for c, x in keep.items() if x}
    _save(p, keep)
    # 받은 날의 값을 그대로 남긴다: 나중에 고쳐진 값과 견줘 검증이 부풀려졌는지 확인할 근거
    _save(STORE / "dex_log" / f"{day:%Y-%m-%d}.json", {c: dict(sorted(x.items())[-3:]) for c, x in keep.items()})
    out: dict[str, pd.Series] = {}
    for c, x in keep.items():
        s = pd.Series(x, dtype=float)
        s.index = pd.to_datetime(s.index, utc=True)
        out[chains[c]] = out[chains[c]].add(s, fill_value=0) if chains[c] in out else s
    return pd.DataFrame(out).sort_index(), len(got)


def _market(names) -> tuple[pd.DataFrame, pd.DataFrame]:
    """후보 코인의 하이퍼리퀴드 일봉 종가와 하루 거래대금."""
    from . import hl
    live = {a["name"] for a in hl._post({"type": "meta"})["universe"] if not a.get("isDelisted")}
    C, V, end = {}, {}, time.time() + WAIT[2]
    for n in sorted(live & set(names)):
        if time.time() > end:
            raise TimeoutError("일봉 받기가 너무 오래 걸림")
        d = hl.candles(n, "1d", days=45)
        if len(d):
            d.index = pd.DatetimeIndex(d.index).floor("D")
            C[n], V[n] = d["close"], d["close"] * d["volume"]
        time.sleep(.2)
    return pd.DataFrame(C), pd.DataFrame(V)


# ---------------------------------------------------------------- 오늘 몫
def compute(asof: pd.Timestamp, e: pd.DataFrame, ad: pd.DataFrame, dex: pd.DataFrame, close: pd.DataFrame, usd: pd.DataFrame) -> dict:
    """asof(마지막으로 끝난 날) 마감에 들고 있을 온체인 몫. 자료는 asof 하루 전까지만 본다."""
    day, out, bad = asof - pd.Timedelta(days=1), {}, []
    ix = pd.date_range(day - pd.Timedelta(days=500), day)
    s = dollar(e.reindex(ix)).iloc[-1]
    if np.isfinite(s):
        out["BTC"] = BTC_W * (2 * float(s) - 1)
    else:
        s, _ = None, bad.append("달러 유입(최근 전송 기록이 모자람)")
    w = pd.Series(dtype=float)
    if len(close):
        i2 = pd.date_range(day - pd.Timedelta(days=60), day)
        sc = score(dex.reindex(i2), ad.reindex(i2), eligible(close.reindex(i2), usd.reindex(i2)))
        if sc.iloc[-1].count() >= MIN_N:
            w = usage(sc).iloc[-1].fillna(0.0) * USE_W
            w = w[w != 0]
    if not len(w):
        bad.append("쓰임 증가(비교할 코인이 모자람)")
    for c, x in w.items():
        out[c] = out.get(c, 0.0) + float(x)
    return {"weights": out, "usage": {c: float(x) for c, x in w.items()}, "dollar": None if s is None else round(float(s), 3), "bad": bad, "day": f"{day:%Y-%m-%d}"}


def today(asof: pd.Timestamp, t: datetime | None = None) -> dict:
    """오늘 몫을 자료를 받아 계산한다(같은 날은 한 번만). 어떤 오류도 밖으로 던지지 않는다: 그 몫만 빠진다."""
    t = t or datetime.now(timezone.utc)
    if _CACHE.get("asof") == asof and (not _CACHE["out"]["bad"] or time.time() < _CACHE["until"]):
        return _CACHE["out"]
    bad, e, ad, dex, C, V = [], *[pd.DataFrame() for _ in range(5)]
    try:
        need = [x for x in missing(t) if pd.Timestamp(x, tz="UTC") >= asof - pd.Timedelta(days=3)][:3]
        if need:
            th = threading.Thread(target=lambda: [get_day(d) for d in need], daemon=True)
            th.start()
            th.join(WAIT[0])
        e, ad = _days()
    except Exception as err:  # noqa: BLE001
        bad.append(f"전송 기록 오류: {err}")
        e = pd.DataFrame(columns=["in", "out", "new"], index=pd.DatetimeIndex([], tz="UTC"), dtype=float)
    try:
        dex, n = _dex(asof - pd.Timedelta(days=1))
        if n < len(_map()["chains"]) * .6:
            bad.append(f"DefiLlama에서 체인 {n}개만 받음")
        C, V = _market({*_map()["chains"].values(), *ad.columns})
    except Exception as err:  # noqa: BLE001
        bad.append(f"거래대금·시세 오류: {err}")
        C, V = pd.DataFrame(), pd.DataFrame()
    try:
        out = compute(asof, e, ad, dex, C, V)
    except Exception as err:  # noqa: BLE001
        log.exception("온체인 몫 계산 실패")
        out = {"weights": {}, "usage": {}, "dollar": None, "bad": [f"계산 오류: {err}"], "day": ""}
    out["bad"] += bad
    _CACHE.update(asof=asof, out=out, until=time.time() + 600)
    log.info("온체인 몫: 달러 유입 %s, 쓰임 %d개, 문제 %s", out["dollar"], len(out["usage"]), out["bad"])
    return out


def add(plan: dict, got: dict, alias: dict) -> dict:
    """전략5 계획(코인 이름은 바이낸스식)에 온체인 몫을 얹은 마지막 날 목표와 매매 근거."""
    back = {v: k for k, v in alias.items()}
    w = {back.get(c, c): x for c, x in got["weights"].items()}
    T = plan["target"]
    base = T.iloc[-1].fillna(0.0) if len(T) else pd.Series(dtype=float)
    tot = base.add(pd.Series(w, dtype=float), fill_value=0.0)
    parts = {"use": {back.get(c, c): x for c, x in got["usage"].items()},
             "usd": {"BTC": BTC_W * (2 * got["dollar"] - 1)} if got["dollar"] is not None else {}}
    why = {}
    for c, x in tot.items():
        if not x:
            continue
        sgn = 1 if x > 0 else -1
        b = float(base.get(c, 0.0))
        part = [[k, s, m * abs(b)] for k, s, m in (plan.get("why") or {}).get(c, []) if b * sgn > 0]
        part += [[k, sgn, abs(p[c])] for k, p in parts.items() if p.get(c, 0.0) * sgn > 0]
        s = sum(m for *_, m in part)
        if s:
            why[c] = [[k, g, round(m / s, 3)] for k, g, m in sorted(part, key=lambda z: -z[2]) if m / s >= .1]
    return {**plan, "target": pd.DataFrame([tot], index=T.index[-1:] if len(T) else [pd.Timestamp(0, tz="UTC")]), "why": why}
