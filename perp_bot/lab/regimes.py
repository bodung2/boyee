"""장세를 잘게 나눠 칸마다 다른 매매법을 쓰면 나아지는가(docs/STRATEGY_FINDINGS.md 5-22). 결과를 보기 전에 정한 규칙.

    python -m perp_bot.lab.regimes build     # 매매법별 하루 수익(바이낸스 40개 코인) → data/lab/deep/sleeves.pkl
    python -m perp_bot.lab.regimes split     # 1~64칸 × 가짜 장세(날짜 밀기)
    python -m perp_bot.lab.regimes synth     # 정답을 아는 가상 시장에서 필요한 햇수
    python -m perp_bot.lab.regimes stable    # 칸별 법칙이 앞·뒤 절반에서 같은지
    python -m perp_bot.lab.regimes tilt      # 전략6의 크기만 칸마다 조절
    python -m perp_bot.lab.regimes prior     # 자료 없이 이유로 정한 8칸 표
    python -m perp_bot.lab.regimes stress    # 앞으로 1년을 2만 번 다시 섞어 보기
    python -m perp_bot.lab.regimes markets   # 주식·원자재·환율·금리에서 같은 장세 법칙이 있는지
장세 스위치 6개(모두 그날 마감까지 아는 값): BTC 100일선 위, 30일 흔들림 > 지난 1년 중앙, BTC 20일 수익 > 0, 20일 오른 코인 절반 넘음,
7일 평균 펀딩 > 지난 1년 중앙, 코인 간 수익 차이(20일) > 지난 1년 중앙. k개를 고르면 2^k칸이고, 고르는 조합은 모두 해 보고 평균낸다.
칸마다 그때까지의 기록으로 ① 가장 잘된 3개(고르기) ② 전체 평균 쪽으로 당긴 추정(당기기, n0=180일)으로 몫을 정한다."""
import itertools
import sys
import time

import numpy as np
import pandas as pd

from .. import multi
from . import data as D
from . import deep as X

P_ = X.OUT / "sleeves.pkl"
SW = ["100일선", "흔들림", "20일", "오른코인", "펀딩", "차이"]
Y = 365 ** .5


def sh(r):
    return float(np.mean(r) / np.std(r) * Y)


def build():
    from . import fusion as F
    from . import strategies as S
    ctx, sp, W = S.Ctx(), {s.key: s for s in S.SPECS}, {}
    for k in multi.LAB_OK:
        with multi._capture() as got:
            sp[k].fn(ctx, **(multi.PARTS.get(k) or multi.lab_params(k)))
        W[k] = pd.DataFrame(got.get("w", {})).fillna(0.)
    u = sorted(set().union(*[set(w.columns) for w in W.values()]))
    P = F.panel(ctx.bars("1d", u), ctx.fund(u))
    c, W = P["close"], {k: w.reindex(P["close"].index).ffill().fillna(0.) for k, w in W.items()}
    r = c.pct_change(fill_method=None)
    o = pd.Series(1., c.index).to_frame("BTC")
    W |= {"btc_long": o, "btc_short": -o, "alt_short": pd.DataFrame(-1., c.index, c.columns).where(c.notna()).pipe(lambda x: x.div(x.abs().sum(1), axis=0)).fillna(0.) .add(o, fill_value=0)}
    from ..dfinal import weekly
    W["low"] = pd.DataFrame(weekly(-r.rolling(20).std()), c.index, c.columns).iloc[::1]
    R = pd.DataFrame({k: F.run(P, w) for k, w in W.items()})
    m = pd.read_pickle(D.ROOT / "mine" / "mix.pkl").b
    m.index = m.index.tz_localize("UTC")
    R["dip"] = m.reindex(R.index).fillna(0.)
    b, rb = c.BTC, r.BTC
    med = lambda s: s > s.rolling(365, min_periods=90).median()      # noqa: E731
    G = pd.DataFrame({"100일선": b > b.rolling(100).mean(), "흔들림": med(rb.rolling(30).std()), "20일": b > b.shift(20), "오른코인": (c > c.shift(20)).sum(1) > c.shift(20).notna().sum(1) / 2,
                      "펀딩": med(P["fund"].replace(0, np.nan).mean(axis=1).rolling(7).mean()), "차이": med((c / c.shift(20) - 1).std(axis=1))})[SW]
    v = R.rolling(90, min_periods=60).std() * Y
    Z = (R * (.3 / v).clip(upper=3).shift(1)).loc["2020-07-01":"2026-11-30"].fillna(0.)      # 모두 연 흔들림 30%로
    pd.to_pickle((Z, G.reindex(Z.index).astype(int)), P_)
    print(Z.shape, (Z.mean() / Z.std() * Y).round(2).sort_values().to_dict())
    print(G.loc[Z.index].mean().round(2).to_dict())


def policy(Z, s, K, mode, start, n0=180, top=3, cost=.0008, true=None):
    """s: 그날 마감에 아는 칸 번호. t일 몫 = t-1일 칸에서 t-1일까지 기록. 반환: 하루 수익(흔들림 30%), 바뀐 몫."""
    T, N = Z.shape
    st = np.r_[-1, s[:-1]]
    one = np.zeros((T, K))
    one[np.arange(1, T), st[1:]] = 1
    n = np.cumsum(one, 0)
    a = np.cumsum(one[:, :, None] * Z[:, None, :], 0)
    q = np.cumsum(one[:, :, None] * Z[:, None, :] ** 2, 0)
    i = np.arange(start, T)
    c = st[i]
    nn, mu, sq = n[i - 1, c][:, None], a[i - 1, c], q[i - 1, c]
    g = np.cumsum(Z, 0)[i - 1] / i[:, None]
    gv = np.cumsum(Z ** 2, 0)[i - 1] / i[:, None]
    if mode == "고르기":
        m = np.where(nn > 20, mu / np.maximum(nn, 1), g)
        sc = m / np.sqrt(np.where(nn > 20, sq / np.maximum(nn, 1), gv) + 1e-12)
        r = np.argsort(np.argsort(-sc, 1), 1)
        w = ((r < top) & (sc > 0)) / top
    else:
        m = (mu + n0 * g) / (nn + n0)
        w = np.maximum(m, 0) / gv
        w = w / np.maximum(w.sum(1, keepdims=True), 1e-12)
    tr = np.abs(np.diff(w, axis=0, prepend=w[:1])).sum(1)
    p = (w * Z[i]).sum(1) - tr * cost
    if true is not None:                                 # 가상 시장: 운을 뺀 기대 성적(정답 평균으로 채점)
        return float(((w * true[i]).sum(1) - tr * cost)[-730:].mean() / p[-730:].std() * Y), tr.mean()
    return p, tr.mean()


def states(G, sub):
    s = np.zeros(len(G), int)
    for c in sub:
        s = s * 2 + G[c].to_numpy()
    return s


def split():
    Z, G = pd.read_pickle(P_)
    z, ix, a = Z.to_numpy(), Z.index, 365
    rng = np.random.default_rng(1)
    sf = rng.integers(120, len(z) - 120, 60)
    print(f"채점 {ix[a]:%Y-%m-%d}~, 매매법 {z.shape[1]}개. 표: 스위치 조합 평균")
    for mode in ("고르기", "당기기"):
        for k in range(7):
            A, B, I, Q, H, tn = [], [], [], [], [], []
            subs = list(itertools.combinations(SW, k))
            for sub in subs:
                s = states(G, sub)
                r, t = policy(z, s, 2 ** k, mode, a)
                A.append(sh(r))
                tn.append(t)
                H.append([sh(r[: len(r) // 2]), sh(r[len(r) // 2:])])
                B.append([sh(policy(z, np.roll(s, x), 2 ** k, mode, a)[0]) for x in (sf if k else sf[:1])])
                st = np.r_[0, s[:-1]]                                    # 답을 알고 고른 성적(전체 기간으로 칸마다 최고 3개)
                y = np.zeros(len(z))
                for c in range(2 ** k):
                    j = st == c
                    if j.sum() > 5:
                        m = z[j].mean(0) / (z[j].std(0) + 1e-9)
                        y[j] = z[j][:, np.argsort(-m)[:3]].mean(1)
                I.append(sh(y[a:]))
            A, B = np.array(A), np.array(B)
            Q = (B < A[:, None]).mean()
            print(f"{mode} {2 ** k:>2}칸 조합{len(subs):>2} | 처음 보는 날 {A.mean():.2f} ({A.min():.2f}~{A.max():.2f}) 앞/뒤 {np.mean(H, 0).round(2)} | 가짜 장세 {B.mean():.2f} → 진짜가 이긴 비율 {Q:.0%} | 답 보고 고르면 {np.mean(I):.2f} | 하루 교체 {np.mean(tn):.2f}", flush=True)


def spread():
    """칸 사이 '진짜' 차이: 칸별 평균의 흩어짐에서 우연만큼을 뺀 것(연 샤프 단위)."""
    Z, G = pd.read_pickle(P_)
    z = Z.to_numpy()
    z = z / z.std(0)
    out = {}
    for k in range(1, 7):
        v = []
        for sub in itertools.combinations(SW, k):
            st = np.r_[0, states(G, sub)[:-1]]
            m, e, w = [], [], []
            for c in range(2 ** k):
                j = st == c
                if j.sum() > 20:
                    m.append(z[j].mean(0))
                    e.append(z[j].var(0) / j.sum())
                    w.append(j.sum())
            m, e, w = np.array(m), np.array(e), np.array(w)[:, None] / sum(w)
            d = m - (w * m).sum(0)
            v.append(((w * d ** 2).sum(0) - (w * (1 - w) * e).sum(0)).mean())
        out[k] = np.sqrt(max(np.mean(v), 0)) * Y
    return out


def stable():
    """칸별로 어떤 매매법이 평소보다 잘됐나(치우침)가 앞 절반과 뒤 절반에서 같은가. 법칙이 그대로인 가상 시장과 비교."""
    Z, G = pd.read_pickle(P_)
    d, rng, C = spread(), np.random.default_rng(5), np.linalg.cholesky(np.corrcoef(Z.T.to_numpy()) + 1e-9 * np.eye(Z.shape[1]))

    def co(z, s, K):
        st, h, v = np.r_[0, s[:-1]], len(z) // 2, []
        for c in range(K):
            a, b = np.flatnonzero(st[:h] == c), h + np.flatnonzero(st[h:] == c)
            if min(len(a), len(b)) > 20:
                v.append(np.r_[z[a].mean(0) - z[:h].mean(0), z[b].mean(0) - z[h:].mean(0)])
        v = np.array(v)
        n = z.shape[1]
        return np.corrcoef(v[:, :n].ravel(), v[:, n:].ravel())[0, 1]
    z = (Z / Z.std()).to_numpy()
    for k in (1, 2, 3, 4, 5):
        r, q = [], []
        for u in itertools.combinations(SW, k):
            s, K = states(G, u), 2 ** k
            r.append(co(z, s, K))
            f = rng.normal(0, d[k] / Y, (K, z.shape[1]))
            q.append(co(f[np.r_[0, s[:-1]]] + rng.normal(size=z.shape) @ C.T, s, K))
        print(f"{2 ** k:>2}칸: 앞·뒤 절반 상관 {np.nanmean(r):+.2f} | 법칙이 안 변하는 가상 시장이면 {np.nanmean(q):+.2f}", flush=True)


def synth():
    Z, G = pd.read_pickle(P_)
    d = spread()
    print("칸 사이 진짜 차이(연 샤프, 우연 뺌):", {f"{2 ** k}칸": round(v, 2) for k, v in d.items()})
    C = np.linalg.cholesky(np.corrcoef(Z.T.to_numpy()) + 1e-9 * np.eye(Z.shape[1]))
    base, rng = (Z.mean() / Z.std()).to_numpy(), np.random.default_rng(2)
    for k in (1, 3, 5):
        K, real = 2 ** k, states(G, SW[:k])
        for yr in (3, 6, 12, 25, 50):
            T = 365 * yr
            o = []
            for _ in range(12):
                f = rng.normal(0, d[k] / Y, (K, Z.shape[1]))
                f -= f.mean(0)
                s = np.tile(real, yr // 6 + 2)[:T]
                st = np.r_[0, s[:-1]]
                mu = (base + f[st]) * .3 / Y
                z = mu + rng.normal(size=(T, Z.shape[1])) @ C.T * .3 / Y
                tt, top = np.arange(T)[:, None], np.argsort(-(base + f), 1)[:, :3]
                o.append([policy(z, s * 0, 1, "당기기", 365, true=mu)[0], policy(z, s, K, "고르기", 365, true=mu)[0], policy(z, s, K, "당기기", 365, true=mu)[0],
                          mu[tt, top[st]].mean() / z[tt, top[st]].mean(1).std() * Y])
            print(f"{K:>2}칸 자료 {yr:>2}년: 안 나눔 {np.mean(o, 0)[0]:.2f} | 칸마다 고르기 {np.mean(o, 0)[1]:.2f} | 당기기 {np.mean(o, 0)[2]:.2f} | 정답을 알면 {np.mean(o, 0)[3]:.2f}", flush=True)


def tilt():
    """이미 정한 전략6의 크기만 칸마다 조절: 배수 = 그 칸 평균(전체 쪽으로 당김) ÷ 전체 평균, 0.3~1.7배."""
    Z, G = pd.read_pickle(P_)
    m = pd.read_pickle(D.ROOT / "mine" / "mix.pkl")
    x = (m.a + .5 * m.b).loc["2020-07-21":]
    G = G.tz_localize(None).reindex(x.index).fillna(0).astype(int)
    x, a, rng = x.to_numpy(), 365, np.random.default_rng(3)

    def go(s, K):
        st, n, t, y = np.r_[0, s[:-1]], np.zeros(K), np.zeros(K), np.zeros(len(x))
        for i in range(len(x)):
            c = st[i]
            g = t.sum() / max(n.sum(), 1)
            y[i] = x[i] * (np.clip((t[c] + 180 * g) / (n[c] + 180) / g, .3, 1.7) if g > 0 else 1)
            n[c] += 1
            t[c] += x[i]
        return sh(y[a:])
    print(f"전략6 그대로 {sh(x[a:]):.2f}")
    for k in (1, 2, 3, 5):
        A = [(go(states(G, u), 2 ** k), u) for u in itertools.combinations(SW, k)]
        B = [go(np.roll(states(G, u), int(rng.integers(120, len(x) - 120))), 2 ** k) for _, u in A for _ in range(8)]
        v = [q for q, _ in A]
        print(f"{2 ** k:>2}칸 크기 조절: 평균 {np.mean(v):.2f} ({min(v):.2f}~{max(v):.2f}, 가장 나은 것 {max(A)[1]}) | 가짜 장세 {np.mean(B):.2f}, 진짜 평균보다 나은 가짜 {np.mean(np.array(B) > np.mean(v)):.0%}")


PRIOR = {  # 자료로 고르지 않고 이유로 정한 8칸 표(100일선, 흔들림, 20일) → 매매법
    (1, 0, 1): ["xs_mom_long", "tr_tsmom", "btc_long"], (1, 1, 1): ["xs_mom_long", "tr_ma", "fd_xs"], (1, 0, 0): ["sw_pullback", "sw_ndown", "xs_mom"], (1, 1, 0): ["sw_pullback", "dip", "fd_xs"],
    (0, 0, 0): ["tr_tsmom", "low", "fd_xs"], (0, 1, 0): ["dip", "tr_tsmom", "fd_xs"], (0, 0, 1): ["sw_pullback", "low", "fd_xs"], (0, 1, 1): ["fd_xs", "sw_pullback", "dip"]}


def prior():
    Z, G = pd.read_pickle(P_)
    s = states(G, SW[:3])
    st, n = np.r_[-1, s[:-1]], [Z.columns.get_loc]
    M = np.zeros((8, Z.shape[1]))
    for (a, b, c), L in PRIOR.items():
        for q in L:
            M[a * 4 + b * 2 + c, n[0](q)] = 1 / 3
    z, rng = Z.to_numpy(), np.random.default_rng(4)

    def go(st, M):
        w = M[st]
        return ((w * z).sum(1) - np.abs(np.diff(w, axis=0, prepend=w[:1])).sum(1) * .0008)[1:]
    r = pd.Series(go(st, M), Z.index[1:])
    u = go(st * 0, M.mean(0, keepdims=True))
    B = [sh(go(np.roll(st, int(rng.integers(120, len(st) - 120))), M)) for _ in range(300)]
    C = [sh(go(st, M[rng.permutation(8)])) for _ in range(300)]
    print(f"이유로 정한 8칸 {sh(r):.2f} | 같은 매매법을 칸 없이 늘 섞음 {sh(u):.2f} | 날짜 민 가짜 {np.mean(B):.2f}(이긴 비율 {np.mean(np.array(B) < sh(r)):.0%}) | 칸을 뒤섞은 표 {np.mean(C):.2f}(이긴 비율 {np.mean(np.array(C) < sh(r)):.0%})")
    print("해마다", {y: round(sh(g), 2) for y, g in r.groupby(r.index.year)}, "칸 비율", np.bincount(s, minlength=8) / len(s))


MK = {"주식": "^GSPC ^N225 ^GDAXI ^FTSE ^HSI ^KS11 ^BVSP ^NSEI ^AXJO ^GSPTSE ^FCHI ^TWII", "원자재": "GC=F SI=F CL=F NG=F HG=F ZC=F ZS=F ZW=F KC=F SB=F CT=F",
      "환율·금리": "EURUSD=X JPY=X GBPUSD=X AUDUSD=X CAD=X CHF=X NZDUSD=X MXN=X KRW=X ZN=F ZB=F"}


def markets():
    import json
    import urllib.request
    q = X.OUT / "world.pkl"
    C = pd.read_pickle(q) if q.exists() else {}
    for s in " ".join(MK.values()).split():
        if s not in C:
            try:
                u = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(s)}?period1=0&period2=1767225600&interval=1d"
                j = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=20))["chart"]["result"][0]
                C[s] = pd.Series(j["indicators"]["quote"][0]["close"], pd.to_datetime(j["timestamp"], unit="s").normalize(), dtype=float).dropna()
            except Exception as e:  # noqa: BLE001
                print("못 받음", s, e)
            time.sleep(.3)
    pd.to_pickle(C, q)
    c0 = pd.DataFrame({k: v for k, v in _crypto().items()})
    rows = []
    for g, L in [*((g, [(s, C[s]) for s in v.split() if s in C]) for g, v in MK.items()), ("코인", [(c, c0[c].dropna()) for c in c0])]:
        for s, c in L:
            c = c[(c > 0) & ~c.index.duplicated()]
            r = c.pct_change().clip(-.3, .3)
            v = r.rolling(30).std()
            up, hi = c > c.rolling(100).mean(), v > v.rolling(252, min_periods=90).median()
            S = {"추세(20일 방향)": np.sign(c / c.shift(20) - 1), "눌림 사기(3일 RSI<30)": (_rsi(c, 3) < 30) * 1., "그냥 보유": c * 0 + 1}
            for n, w in S.items():
                x = (w / v).shift(1) * r - (w / v).diff().abs().shift(1) * (.0002 if g != "코인" else .0008)
                x = (x.replace([np.inf, -np.inf], np.nan).clip(-8, 8))[200:]
                for a in (True, False):
                    for h in (False, True):
                        y = x[((up == a) & (hi == h)).shift(1, fill_value=False).reindex(x.index)].dropna()
                        if len(y) > 60:
                            rows.append((g, s, n, ("상승" if a else "하락") + ("·거침" if h else "·잔잔"), y.mean(), y.std(), len(y)))
    d = pd.DataFrame(rows, columns=["시장", "s", "법", "칸", "m", "sd", "n"])
    d["z"] = d.m / d.sd
    t = d.groupby(["법", "시장", "칸"]).agg(샤프=("z", lambda x: x.mean() * 252 ** .5), t=("z", lambda x: x.mean() / x.std() * len(x) ** .5)).unstack("칸").round(2)
    print({s: len(v) for s, v in d.groupby("시장").s.unique().items()})
    print(t.to_string())


def _rsi(c, n):
    x = c.diff()
    u, w = x.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean(), (-x.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 * u / (u + w)


def _crypto():
    from . import strategies as S
    return {k: v["close"].tz_localize(None) for k, v in S.Ctx().bars("1d", "broad").items()}


def stress(n=20000, block=20):
    """앞으로 1년을 20일 묶음으로 다시 섞어 2만 번: 전략 손절선(−35%, 시작 금액 대비)에 닿을 확률. 평균 이익이 그대로·절반·0일 때."""
    from ..listing import past_daily
    m = pd.read_pickle(D.ROOT / "mine" / "mix.pkl")
    L = past_daily().tz_localize(None)
    six = (m.a + .5 * m.b).loc["2020-07-21":]
    rng = np.random.default_rng(6)
    for nm, x in (("전략5", m.a.loc["2020-07-21":]), ("전략6", six), ("전략7", six + L.reindex(six.index).fillna(0))):
        x = x.to_numpy()
        ix = ((rng.integers(0, len(x), (n, 19))[:, :, None] + np.arange(block)) % len(x)).reshape(n, -1)[:, :365]
        o = []
        for f in (1, .5, 0):
            e = np.cumprod(1 + x[ix] - x.mean() * (1 - f), 1)
            o.append(f"이익 {f:.0%}: 1년 뒤 중앙 {np.median(e[:, -1]) - 1:+.0%}, 손실로 끝날 확률 {(e[:, -1] < 1).mean():.0%}, 손절선 닿을 확률 {(e.min(1) < .65).mean():.1%}")
        print(nm, " | ".join(o))


if __name__ == "__main__":
    {"build": build, "split": split, "synth": synth, "stable": stable, "tilt": tilt, "stress": stress, "prior": prior, "markets": markets}[sys.argv[1]]()
