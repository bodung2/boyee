"""새 보조지표를 기계가 만들어 내게 하고(공식 조합), 우연을 걸러낸다. 잘 안 쓰는 자료(미결제약정·상위 트레이더·하루 안의 거래 모양)를 재료로 쓴다.

    python -m perp_bot.lab.deep panel          # 재료 만들기(fetch h1·fund, deep_fetch metrics 다음에)
    python -m perp_bot.lab.deep search 0       # 공식 찾기(1·2 = 신호와 수익의 날짜를 어긋나게 한 가짜 자료)
    python -m perp_bot.lab.deep pick 0         # 고정한 규칙으로 뽑아 묶고 2025~26년에 채점
- 재료: 바이낸스 USDT 선물 1시간 봉을 하루로 접으며 만든 31개(아래 RAW). 그날 23시 봉까지로 계산하고 다음 날 01시 시가에 체결(한 시간 여유).
- 공식: 재료에 시간 연산(평균·변화·순위·상관…, 창 길이도 무작위)과 종목끼리 비교를 1~3겹 씌운다. 상수가 고정이 아닌 '적응형 평균'
  (다른 재료가 평소보다 클수록 빨리 따라가는 평균)도 들어 있다.
- 채점: 날마다 순위로 롱·숏을 반반(총 1배) 나누고 1·3·7일로 천천히 바꾼다. 펀딩과 비용(거래대금별 0.055~0.145%)을 뺀다.
- 세 단계: 찾기 2021~23 → 확인 2024 → 마지막 채점 2025~26(여기 성적으로는 고르지 않는다)."""
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numba as nb
import numpy as np
import pandas as pd

from . import data as D
from .mine import side_cost

OUT = D.ROOT / "deep"
RAW = ["ret", "rng", "clv", "qv", "tb", "rv", "skew", "maxh", "upv", "vwapd", "asia", "eu", "us", "eff", "conc", "ac1", "pvc", "last4", "ddn", "res", "beta", "fund",
       "oi", "oiv", "top_pos", "top_cnt", "all_cnt", "taker", "smart", "crowd", "mom"]
T0, T1, T2, T3 = (pd.Timestamp(x, tz="UTC") for x in ("2021-01-01", "2024-01-01", "2025-01-01", "2026-11-28"))
MIN_LIQ = 1e7


def one(s: str):
    df = pd.read_pickle(D.ROOT / "h1" / f"{s}.pkl")
    df = df[df.volume > 0]
    if len(df) < 24 * 60:
        return None
    df = df.reindex(pd.date_range(df.index[0].floor("D"), df.index[-1].floor("D") + pd.Timedelta(hours=23), freq="h")).astype("f8")
    n = len(df) // 24
    A = {k: df[k].to_numpy().reshape(n, 24) for k in ("open", "high", "low", "close", "volume", "quote_volume", "taker_buy_volume")}
    c = df.close.ffill().to_numpy()
    r = np.r_[np.nan, np.diff(np.log(c))].reshape(n, 24)
    ix = df.index[::24]
    q, C = np.nan_to_num(A["quote_volume"]), c.reshape(n, 24)
    x = pd.DataFrame(index=ix)
    hi, lo, cl = np.nanmax(A["high"], 1), np.nanmin(A["low"], 1), C[:, -1]
    x["close"], x["ret"] = cl, r.sum(1)
    x["rng"], x["clv"] = np.log(hi / lo), (2 * cl - hi - lo) / np.where(hi > lo, hi - lo, np.nan)
    Q = q.sum(1)
    x["liq"], x["qv"] = Q, np.log(Q + 1)
    x["tb"] = np.nansum(A["taker_buy_volume"], 1) / np.nansum(A["volume"], 1) - .5
    x["rv"] = np.sqrt((r ** 2).sum(1))
    x["skew"] = (r ** 3).sum(1) / (x.rv.to_numpy() ** 3)
    x["maxh"] = r.max(1)
    x["upv"] = (q * (r > 0)).sum(1) / Q - .5
    x["vwapd"] = np.log(cl / (Q / np.nansum(A["volume"], 1)))
    x["asia"], x["eu"], x["us"], x["last4"] = r[:, :8].sum(1), r[:, 8:14].sum(1), r[:, 14:].sum(1), r[:, -4:].sum(1)
    x["eff"] = np.abs(r.sum(1)) / np.abs(r).sum(1)
    x["conc"] = ((q / Q[:, None]) ** 2).sum(1)
    x["ac1"] = (r[:, 1:] * r[:, :-1]).sum(1) / (r ** 2).sum(1)
    a, b = np.abs(r) - np.abs(r).mean(1, keepdims=True), q - q.mean(1, keepdims=True)
    x["pvc"] = (a * b).sum(1) / np.sqrt((a ** 2).sum(1) * (b ** 2).sum(1))
    p = r.cumsum(1)
    x["ddn"] = (p - np.maximum.accumulate(p, 1)).min(1) / x.rv.to_numpy()
    x["mom"] = np.log(cl) - np.log(pd.Series(cl).shift(30).to_numpy())
    fp = D.ROOT / "fund_all" / f"{s}.pkl"
    f = pd.read_pickle(fp) if fp.exists() else pd.Series(dtype=float)
    f = f.reindex(df.index).fillna(0.0).to_numpy() if len(f) else np.zeros(len(df))
    x["fund"] = f.reshape(n, 24).sum(1)
    mp = D.ROOT / "metrics" / f"{s}.pkl"
    m = pd.read_pickle(mp) if mp.exists() else pd.DataFrame()
    if len(m):
        g = m.replace(0, np.nan).groupby(m.index.floor("D"))
        z = g.last().reindex(ix)
        t = g["taker"].mean().reindex(ix)
        x["oi"], x["oiv"] = np.log(z.oi), np.log(z.oi_usd / Q)
        x["top_pos"], x["top_cnt"], x["all_cnt"], x["taker"] = np.log(z.top_pos), np.log(z.top_cnt), np.log(z.all_cnt), np.log(t)
        x["smart"], x["crowd"] = x.top_pos - x.all_cnt, x.top_pos - x.top_cnt      # 큰손 금액 대 전체 계좌 수, 큰손 안에서 금액 대 계좌 수
    # 01시 시가 → 다음 날 01시 시가. t행 = t일 마감 뒤에 들어가 하루 든 수익(펀딩 뺀 값)
    O1 = pd.Series(A["open"][:, 1], ix).fillna(pd.Series(C[:, 0], ix))
    fs = pd.Series(f).rolling(24).sum().to_numpy().reshape(n, 24)[:, 1]
    x["fwd"] = (O1.shift(-2) / O1.shift(-1) - 1) - pd.Series(fs, ix).shift(-2)
    x.loc[x.liq <= 0, "fwd"] = np.nan
    return s, x.astype("f4")


def panel():
    OUT.mkdir(parents=True, exist_ok=True)
    syms = sorted(p.stem for p in (D.ROOT / "h1").glob("*USDT.pkl"))
    with ProcessPoolExecutor(4) as ex:
        got = dict(x for x in ex.map(one, syms, chunksize=8) if x)
    ix = pd.date_range("2020-06-01", "2026-11-30", tz="UTC")
    P = {k: np.full((len(ix), len(got)), np.nan, "f4") for k in ["close", "liq", "fwd", *RAW]}
    for j, x in enumerate(got.values()):
        x = x.reindex(ix)
        for k, v in P.items():
            if k in x:
                v[:, j] = x[k].to_numpy()
    names = list(got)
    b = P["ret"][:, names.index("BTCUSDT")]
    R = pd.DataFrame(P["ret"])
    B = pd.Series(b)
    beta = R.rolling(60, min_periods=30).cov(B).div(B.rolling(60, min_periods=30).var(), axis=0)
    P["beta"], P["res"] = beta.to_numpy("f4"), (R - beta.shift().mul(B, axis=0)).to_numpy("f4")
    L = pd.DataFrame(P["liq"]).rolling(30, min_periods=20).median()
    age = np.isfinite(P["close"]).cumsum(0)
    corr = R.rolling(60, min_periods=30).corr(B)
    # 코인만: BTC와 거의 안 움직이는 주식·원자재·스테이블 선물을 뺀다
    P["U"] = ((L >= MIN_LIQ) & (corr > .15) & (R.rolling(30, min_periods=20).std() > .012)).to_numpy() & (age >= 45) & np.isfinite(P["fwd"])
    P["cost"] = side_cost(L.fillna(0).to_numpy()).astype("f4") + .0001
    np.savez(OUT / "panel.npz", names=np.array(names), ix=ix.tz_localize(None).values, **P)
    u = P["U"].sum(1)
    print("종목", len(names), "날마다 대상", {str(ix[i])[:7]: int(u[i]) for i in range(220, len(ix), 180)})


# ---------------------------------------------------------------- 연산(행 = 날, 열 = 종목)
@nb.njit(cache=True)
def _roll(x, w, op):
    T, N = x.shape
    out = np.full((T, N), np.nan, np.float32)
    for j in range(N):
        for t in range(w - 1, T):
            v = x[t, j]
            if not np.isfinite(v):
                continue
            n = 0; s = 0.; s2 = 0.; mx = -1e30; k = 0; less = 0; s3 = 0.
            for i in range(w):
                y = x[t - i, j]
                if np.isfinite(y):
                    n += 1; s += y; s2 += y * y
                    s3 += y * (w - i)
                    if y > mx:
                        mx = y; k = i
                    if y < v:
                        less += 1
            if n < max(2, w // 2):
                continue
            m = s / n
            if op == 0: out[t, j] = m
            elif op == 1: out[t, j] = np.sqrt(max(s2 / n - m * m, 0))
            elif op == 2:
                sd = np.sqrt(max(s2 / n - m * m, 0))
                if sd > 1e-9: out[t, j] = (v - m) / sd
            elif op == 3: out[t, j] = less / n
            elif op == 4: out[t, j] = -k / w
            elif op == 5: out[t, j] = s3 * 2 / (w * (w + 1)) - m
            elif op == 6:
                y = x[t - w + 1, j]
                if np.isfinite(y): out[t, j] = v - y
    return out


@nb.njit(cache=True)
def _corr(x, z, w):
    T, N = x.shape
    out = np.full((T, N), np.nan, np.float32)
    for j in range(N):
        for t in range(w - 1, T):
            n = 0; a = b = aa = bb = ab = 0.
            for i in range(w):
                p, q = x[t - i, j], z[t - i, j]
                if np.isfinite(p) and np.isfinite(q):
                    n += 1; a += p; b += q; aa += p * p; bb += q * q; ab += p * q
            if n >= max(4, w // 2):
                va, vb = aa / n - (a / n) ** 2, bb / n - (b / n) ** 2
                if va > 1e-12 and vb > 1e-12: out[t, j] = (ab / n - a * b / n / n) / np.sqrt(va * vb)
    return out


@nb.njit(cache=True)
def _adapt(x, g, w):
    """적응형 평균에서 벗어난 정도: g(0~1)가 클수록 빨리 따라간다."""
    T, N = x.shape
    out = np.full((T, N), np.nan, np.float32)
    lo, hi = 2. / (4 * w + 1), 2. / 3
    for j in range(N):
        e = np.nan
        for t in range(T):
            v = x[t, j]
            if not np.isfinite(v): continue
            k = g[t, j] if np.isfinite(g[t, j]) else .3
            a = (lo + k * (hi - lo)) ** 2
            e = v if not np.isfinite(e) else e + a * (v - e)
            out[t, j] = v - e
    return out


@nb.njit(cache=True)
def _rank(x, U):
    """그날 대상 종목 안의 순위(-0.5~0.5)."""
    T, N = x.shape
    out = np.full((T, N), np.nan, np.float32)
    for t in range(T):
        idx = np.flatnonzero(U[t] & np.isfinite(x[t]))
        n = len(idx)
        if n < 12: continue
        o = np.argsort(x[t][idx], kind="mergesort")
        i = 0
        v = x[t][idx][o]
        while i < n:
            k = i
            while k + 1 < n and v[k + 1] == v[i]: k += 1
            for z in range(i, k + 1): out[t, idx[o[z]]] = ((i + k) / 2) / (n - 1) - .5
            i = k + 1
    return out


@nb.njit(cache=True)
def _score(s, fwd, cost, U, h):
    """s: 순위 신호. 롱·숏 합 1배, 지수 평균으로 h일쯤 들고 간다. → 비용 전·후 하루 수익, 회전."""
    T, N = s.shape
    g = np.zeros(T); c = np.zeros(T); tv = np.zeros(T)
    w = np.zeros(N); a = 1. / h
    for t in range(T):
        tot = 0.
        for j in range(N):
            if U[t, j] and np.isfinite(s[t, j]): tot += abs(s[t, j])
        for j in range(N):
            y = s[t, j] / tot if tot > 0 and U[t, j] and np.isfinite(s[t, j]) else 0.
            nw = w[j] + a * (y - w[j]) if U[t, j] else 0.
            d = abs(nw - w[j]); w[j] = nw
            c[t] += d * (cost[t, j] if np.isfinite(cost[t, j]) else .0015); tv[t] += d
            if nw != 0. and np.isfinite(fwd[t, j]): g[t] += nw * fwd[t, j]
            w[j] = nw
    return g, c, tv


WIN = (3, 5, 7, 10, 14, 20, 30, 45, 60)
TS = ("mean", "std", "z", "tsrank", "since_max", "tilt", "delta")


def gen(q, depth):
    """무작위 공식(중첩 튜플)."""
    if depth == 0 or q.random() < .08:
        return ("raw", RAW[q.integers(len(RAW))])
    u = q.random()
    if u < .52:
        return ("ts", TS[q.integers(7)], int(q.choice(WIN)), gen(q, depth - 1))
    if u < .62:
        return ("corr", int(q.choice(WIN[2:])), gen(q, depth - 1 if q.random() < .3 else 0), gen(q, 0))
    if u < .72:
        return ("adapt", int(q.choice(WIN)), gen(q, 0), gen(q, 0))
    return (("mul", "sub", "add", "gate")[q.integers(4)], gen(q, depth - 1), gen(q, depth - 1))


def text(f):
    if f[0] == "raw": return f[1]
    if f[0] == "ts": return f"{f[1]}{f[2]}({text(f[3])})"
    if f[0] in ("corr", "adapt"): return f"{f[0]}{f[1]}({text(f[2])}, {text(f[3])})"
    return f"{f[0]}({text(f[1])}, {text(f[2])})"


class Ev:
    def __init__(self, P):
        self.P, self.U, self.memo = P, P["U"], {}

    def __call__(self, f, top=True):
        if f in self.memo: return self.memo[f]
        k = f[0]
        if k == "raw": x = self.P[f[1]]
        elif k == "ts": x = _roll(self(f[3], False), f[2], TS.index(f[1]))
        elif k == "corr": x = _corr(self(f[2], False), self(f[3], False), f[1])
        elif k == "adapt": x = _adapt(self(f[2], False), _roll(self(f[3], False), 60, 3), f[1])
        else:
            a, b = _rank(self(f[1], False), self.U), _rank(self(f[2], False), self.U)
            x = a * b if k == "mul" else a - b if k == "sub" else a + b if k == "add" else np.where(b > 0, a, np.float32(0) * b)
        if not top and len(self.memo) < 60: self.memo[f] = x
        return x


def load():
    z = np.load(OUT / "panel.npz", allow_pickle=True)
    return {k: z[k] for k in z.files}


def sh(r):
    s = r.std()
    return r.mean() / s * 365 ** .5 if s > 0 else 0.


def _job(a):
    seed, n, null = a
    P = load()
    ix = pd.DatetimeIndex(P["ix"])
    cut = [int(np.searchsorted(ix, x.tz_localize(None))) for x in (T0, T1, T2, T3)]
    fwd = P["fwd"]
    if null:                                  # 날짜를 통째로 돌려 신호와 수익의 연결만 끊는다(종목 사이 관계는 유지)
        k = 400 + 37 * null
        fwd = np.roll(fwd, k, 0)
    q, E, out, seen = np.random.default_rng(seed), Ev(P), [], set()
    a0, a1, a2, a3 = cut
    while len(out) < n:
        f = gen(q, int(q.choice([1, 2, 2, 3])))
        if f in seen or f[0] == "raw" and q.random() < .5: continue
        seen.add(f)
        s = _rank(E(f), P["U"])
        if np.isfinite(s[a0:a1]).sum() < 2e4 or np.nanstd(s[a0:a1]) < .05:
            out.append(None); continue
        best = None
        for h in (1, 3, 7):
            g, c, tv = _score(s, fwd, P["cost"], P["U"], h)
            for sg in (1, -1):
                r = sg * g - c
                v = r[a0:a1]; v = v[np.flatnonzero(tv[a0:a1])[0]:] if tv[a0:a1].any() else v
                if len(v) < 300: continue
                t = v.mean() / v.std() * len(v) ** .5
                if best is None or t > best[0]: best = (t, h, sg, sh(v), sh(r[a1:a2]), sh(r[a2:a3]), tv[a0:a3].mean(), sh(sg * g[a0:a1]), r.astype("f4"))
        out.append((f, *best) if best else None)
    return [x if x is None or x[1] > 2 else (*x[:-1], None) for x in out]


def search(null=0, n=12000, w=4):
    t = time.time()
    with ProcessPoolExecutor(w) as ex:
        got = [x for y in ex.map(_job, [(i + 1000 * null, n // 40, null) for i in range(40)]) for x in y]
    r = [x for x in got if x]
    pd.to_pickle(r, OUT / f"search{null}.pkl")
    a = np.array([x[1] for x in r]); v = np.array([x[5] for x in r]); z = np.array([x[6] for x in r])
    print(("가짜" if null else "진짜"), "공식", len(r), f"{time.time() - t:.0f}초")
    for th in (2, 3, 4):
        m = a > th
        print(f"  찾기 t>{th}: {m.sum()}개({m.mean():.2%}) · 확인(2024) 샤프>1: {(m & (v > 1)).sum()} · 그것들의 2025~26 샤프 중앙 {np.median(z[m & (v > 1)]) if (m & (v > 1)).any() else np.nan:.2f}, 플러스 {np.mean(z[m & (v > 1)] > 0) if (m & (v > 1)).any() else np.nan:.0%} · (확인 안 거친 것 중앙 {np.median(z[m]) if m.any() else np.nan:.2f})", flush=True)


def pick(null=0, tmin=2.5, vmin=.5, k=20, cmax=.5):
    """뽑는 규칙(결과를 보기 전에 고정): 찾기 t>2.5, 확인(2024) 샤프>0.5인 공식을 t 순서로, 이미 뽑은 것과 상관 0.5 미만이면 담아 최대 20개. 같은 비중."""
    ix = pd.DatetimeIndex(load()["ix"])
    r = [x for x in pd.read_pickle(OUT / f"search{null}.pkl") if x[1] > tmin and x[5] > vmin and x[-1] is not None]
    r.sort(key=lambda x: -x[1])
    a, c = ix.searchsorted(T0.tz_localize(None)), ix.searchsorted(T2.tz_localize(None))
    got = []
    for x in r:
        if len(got) < k and all(abs(np.corrcoef(x[-1][a:c], y[-1][a:c])[0, 1]) < cmax for y in got):
            got.append(x)
    print("가짜" if null else "진짜", "조건 통과", len(r), "→ 뽑음", len(got))
    if not got:
        return None
    m = pd.Series(np.mean([x[-1] for x in got], 0), ix + pd.Timedelta(days=1))[T0.tz_localize(None):T3.tz_localize(None)]
    if not null:
        for x in got:
            print(f"  {text(x[0]):<70} 보유 {x[2]}일 부호 {x[3]:+d} 찾기 {x[4]:.2f} 확인 {x[5]:.2f} 마지막 {x[6]:.2f} 회전 {x[7]:.2f}")
    print("  묶음 샤프: 찾기", *(f"{b[:4]}~ {sh(m[b:e]):.2f}(연 {m[b:e].mean() * 365:+.0%})" for b, e in (("2021", "2023"), ("2024", "2024"), ("2025", "2026"), ("2025", "2025"), ("2026", "2026"))))
    m.to_pickle(OUT / f"pick{null}.pkl")
    return m


if __name__ == "__main__":
    k = sys.argv[1]
    if k == "panel":
        panel()
    elif k == "pick":
        pick(int(sys.argv[2]))
    else:
        search(int(sys.argv[2]), int(sys.argv[3]) if len(sys.argv) > 3 else 12000)
