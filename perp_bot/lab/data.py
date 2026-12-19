"""전략 실험실 데이터: 바이낸스 공개 데이터 저장소(data.binance.vision, 키 불필요)의 선물·현물 봉과 펀딩비.

- 월별 묶음(zip)을 받아 data/lab/ 아래에 코인·봉 간격별로 저장해 두고, 다음 실행에서는 새 달만 더 받는다.
- 이번 달은 일별 묶음으로 채운다(어제까지). 펀딩비는 월별 묶음만 있어 이번 달은 비어 있을 수 있다.
- 시각은 모두 UTC, 인덱스 = 봉 시작 시각. 하이퍼리퀴드 시세와 주요 코인은 거의 같다(같은 코인의 무기한 선물).
"""
from __future__ import annotations

import io
import logging
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)

BASE = "https://data.binance.vision/data"
ROOT = Path(__file__).resolve().parents[2] / "data" / "lab"
FIRST = pd.Timestamp("2019-09-01")          # 바이낸스 USDT 무기한 선물 시작
COLS = ["open_time", "open", "high", "low", "close", "volume", "close_time", "quote_volume", "count",
        "taker_buy_volume", "taker_buy_quote_volume", "ignore"]
KEEP = ["open", "high", "low", "close", "volume", "quote_volume", "taker_buy_volume"]


def _get(url: str, tries: int = 4) -> bytes | None:
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "boyee-lab"}),
                                        timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            err = e
        except Exception as e:  # noqa: BLE001  (끊김·시간 초과는 잠깐 쉬고 다시)
            err = e
        time.sleep(1.5 * (i + 1))
    log.warning("받기 실패 %s (%s)", url, err)
    raise RuntimeError(f"받기 실패: {url}")


def _read_zip(raw: bytes) -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        txt = z.read(z.namelist()[0])
    first = txt[:20].decode(errors="ignore")
    header = 0 if first[:1].isalpha() else None
    return pd.read_csv(io.BytesIO(txt), header=header)


def _klines_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or not len(df):
        return pd.DataFrame(columns=KEEP)
    df = df.iloc[:, :12].copy()
    df.columns = COLS
    t = pd.to_numeric(df["open_time"], errors="coerce")
    t = t.where(t < 1e14, t // 1000)          # 현물 2025년부터는 마이크로초
    df.index = pd.to_datetime(t, unit="ms", utc=True)
    return df[KEEP].astype(float)


def _months(start: pd.Timestamp, end: pd.Timestamp) -> list[str]:
    return [p.strftime("%Y-%m") for p in pd.period_range(start, end, freq="M")]


def _path(kind: str, sym: str, iv: str) -> Path:
    return ROOT / kind / f"{sym}_{iv}.pkl"


def _load_cache(p: Path) -> tuple[pd.DataFrame | None, dict]:
    if p.exists():
        try:
            obj = pd.read_pickle(p)
            return obj["df"], obj.get("meta", {})
        except Exception:  # noqa: BLE001
            pass
    return None, {}


def _save_cache(p: Path, df: pd.DataFrame, meta: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    pd.to_pickle({"df": df, "meta": meta}, p)


def klines(sym: str, iv: str = "1d", market: str = "futures", start: pd.Timestamp = FIRST,
           workers: int = 8, refresh: bool = True) -> pd.DataFrame:
    """sym 예: 'BTC'(USDT 붙임). market: 'futures'(USDT 무기한) 또는 'spot'."""
    pair = sym if sym.endswith("USDT") else sym + "USDT"
    root = f"{BASE}/futures/um" if market == "futures" else f"{BASE}/spot"
    p = _path(market, pair, iv)
    cached, meta = _load_cache(p)
    if cached is not None and not refresh:
        return cached
    now = pd.Timestamp.now(tz="UTC").tz_localize(None)
    this_month = now.strftime("%Y-%m")
    recent = (now - pd.Timedelta(days=45)).strftime("%Y-%m")   # 이보다 최근 달은 월 묶음이 늦게 올라올 수 있다
    done = set(meta.get("months", []))       # 받은 달(상장 전이라 없던 달 포함)
    todo = [m for m in _months(start, now - pd.offsets.MonthBegin(1)) if m not in done]
    parts = [cached] if cached is not None else []

    def month(m):
        raw = _get(f"{root}/monthly/klines/{pair}/{iv}/{pair}-{iv}-{m}.zip")
        return m, (_klines_frame(_read_zip(raw)) if raw else None)

    with ThreadPoolExecutor(workers) as ex:
        for m, df in ex.map(month, todo):
            if df is not None or m < recent:
                done.add(m)
            if df is not None and len(df):
                parts.append(df)
    stable = pd.concat(parts) if parts else pd.DataFrame(columns=KEEP)
    stable = stable[~stable.index.duplicated(keep="last")].sort_index()
    _save_cache(p, stable, {"months": sorted(done)})
    # 월 묶음이 아직 없는 달(이번 달 등)은 일별 묶음으로 어제까지 채운다(저장하지 않고 매번 받는다)
    open_months = {m for m in _months(now - pd.Timedelta(days=62), now) if m not in done} | {this_month}
    if stable.empty and start > now - pd.Timedelta(days=62):
        open_months = set(_months(start, now))
    days = [d.strftime("%Y-%m-%d") for d in pd.date_range(now.normalize() - pd.Timedelta(days=62),
                                                         now.normalize() - pd.Timedelta(days=1))
            if d.strftime("%Y-%m") in open_months]

    def day(d):
        raw = _get(f"{root}/daily/klines/{pair}/{iv}/{pair}-{iv}-{d}.zip")
        return _klines_frame(_read_zip(raw)) if raw else None

    with ThreadPoolExecutor(workers) as ex:
        daily = [df for df in ex.map(day, days) if df is not None and len(df)]
    out = pd.concat([stable] + daily) if daily else stable
    return out[~out.index.duplicated(keep="last")].sort_index()


def funding(sym: str, start: pd.Timestamp = FIRST, workers: int = 8, refresh: bool = True) -> pd.Series:
    """펀딩비(롱이 숏에게 내는 비율, 보통 8시간마다). 인덱스 = 정산 시각(UTC)."""
    pair = sym if sym.endswith("USDT") else sym + "USDT"
    p = _path("funding", pair, "f")
    cached, meta = _load_cache(p)
    if cached is not None and not refresh:
        return cached
    now = pd.Timestamp.now(tz="UTC").tz_localize(None)
    done = set(meta.get("months", []))
    todo = [m for m in _months(start, now - pd.offsets.MonthBegin(1)) if m not in done]
    parts = [cached] if cached is not None else []

    def month(m):
        raw = _get(f"{BASE}/futures/um/monthly/fundingRate/{pair}/{pair}-fundingRate-{m}.zip")
        if not raw:
            return m, None, False
        df = _read_zip(raw)
        if df.shape[1] < 3:
            return m, None, True
        s = pd.Series(pd.to_numeric(df.iloc[:, 2], errors="coerce").values,
                      index=pd.to_datetime(pd.to_numeric(df.iloc[:, 0], errors="coerce"), unit="ms", utc=True))
        return m, s.dropna(), True

    cur_month = now.strftime("%Y-%m")
    with ThreadPoolExecutor(workers) as ex:
        for m, s, ok in ex.map(month, todo):
            # 지난달 묶음이 아직 안 올라왔으면 다음에 다시 받는다
            if ok or m < (now - pd.Timedelta(days=45)).strftime("%Y-%m"):
                done.add(m)
            if s is not None and len(s):
                parts.append(s)
    out = pd.concat(parts) if parts else pd.Series(dtype=float)
    out = out[~out.index.duplicated(keep="last")].sort_index()
    out.index = out.index.floor("min")
    _save_cache(p, out, {"months": sorted(done), "cur": cur_month})
    return out


# 2021년 초 바이낸스 선물에서 거래되던 대형 코인(나중에 망하거나 이름이 바뀐 코인 포함: LUNA·FTM·MATIC 등).
# 지금 살아남은 코인만 고르면 결과가 좋게 나오므로(생존 편향) 그때 기준으로 고정한다.
BROAD = ("BTC", "ETH", "BNB", "XRP", "ADA", "DOGE", "DOT", "LINK", "LTC", "BCH", "EOS", "TRX", "XLM", "ETC", "FIL",
         "UNI", "AAVE", "SUSHI", "SOL", "AVAX", "MATIC", "LUNA", "ATOM", "ALGO", "VET", "THETA", "XTZ", "NEO", "ZEC",
         "DASH", "XMR", "COMP", "MKR", "YFI", "SNX", "CRV", "1INCH", "NEAR", "GRT", "FTM")
# 짧은 봉(5분·15분) 매매는 호가가 두꺼운 큰 코인만
MAJORS = ("BTC", "ETH", "SOL", "XRP", "DOGE")


def load_many(syms, iv: str, market: str = "futures", min_bars: int = 200) -> dict[str, pd.DataFrame]:
    out = {}
    for s in syms:
        try:
            df = klines(s, iv, market)
        except Exception as e:  # noqa: BLE001
            log.warning("%s %s 실패: %s", s, iv, e)
            continue
        if len(df) >= min_bars:
            out[s] = df
    return out


def load_funding(syms) -> dict[str, pd.Series]:
    out = {}
    for s in syms:
        try:
            f = funding(s)
        except Exception as e:  # noqa: BLE001
            log.warning("%s 펀딩 실패: %s", s, e)
            continue
        if len(f):
            out[s] = f
    return out


def hl_daily(coin: str, refresh: bool = True, days: int = 1400) -> pd.DataFrame:
    """하이퍼리퀴드 일봉(종가 확정분만). 코인별 캐시 뒤로만 더 받는다. 실험실 전체 묶음(all_1d.pkl)이 있으면 거기서 시작."""
    from .. import hl
    p = ROOT / "hl" / "candles" / f"{coin}_1d.pkl"
    if p.exists():
        old = pd.read_pickle(p)
    else:
        allp = ROOT / "hl" / "candles" / "all_1d.pkl"
        old = pd.read_pickle(allp).get(coin, pd.DataFrame()) if allp.exists() else pd.DataFrame()
    if refresh or not len(old):
        need = days if not len(old) else max(3, (pd.Timestamp.now(tz="UTC") - old.index[-1]).days + 3)
        try:
            new = hl.candles(coin, "1d", days=need)
        except Exception as e:  # noqa: BLE001
            log.warning("하이퍼리퀴드 일봉 %s 실패: %s", coin, e)
            new = pd.DataFrame()
        if len(new):
            old = pd.concat([old, new]) if len(old) else new
            old = old[~old.index.duplicated(keep="last")].sort_index()
            p.parent.mkdir(parents=True, exist_ok=True)
            old.to_pickle(p)
    return old


def hl_funding(coin: str, refresh: bool = True, days: int = 1400) -> pd.Series:
    """하이퍼리퀴드 펀딩비(1시간마다, 2023-05~). 받아 둔 것 뒤로만 더 받는다."""
    from .. import hl
    p = ROOT / "hl" / f"{coin}_funding.pkl"
    old = pd.read_pickle(p) if p.exists() else pd.Series(dtype=float)
    if refresh or not len(old):
        days = days if not len(old) else max(2, (pd.Timestamp.now(tz="UTC") - old.index[-1]).days + 2)
        try:
            new = hl.funding(coin, days=days)
        except Exception as e:  # noqa: BLE001
            log.warning("하이퍼리퀴드 펀딩 %s 실패: %s", coin, e)
            new = pd.Series(dtype=float)
        if len(new):
            old = pd.concat([old, new])
            old = old[~old.index.duplicated(keep="last")].sort_index()
            p.parent.mkdir(parents=True, exist_ok=True)
            old.to_pickle(p)
    s = old.copy()
    if len(s):
        s.index = s.index.floor("h")
        s = s[~s.index.duplicated(keep="last")]
    return s
