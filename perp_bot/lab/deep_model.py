"""상수가 계속 바뀌는 예측 모델: 최근 자료로 석 달마다 다시 맞춰 '코인끼리 누가 더 오를까'를 예측한다.

    python -m perp_bot.lab.deep_model [null]     # deep panel 다음에. pip install lightgbm
- 입력: deep.py 재료 31개의 당일·5일 평균·20일 평균·평소 대비(60일) 순위 = 124개. 모두 그날 종목 사이 순위.
- 맞히는 값: 다음 1일·5일 수익(펀딩 뺀 값)의 그날 순위. 5-10의 '한 종목 오를 확률'과 달리 코인끼리의 차이를 맞힌다.
- 모델: 능형 회귀(천천히 잊기), 부스팅(최근 2년만). 맞춘 날과 쓰는 날 사이를 7일 띄운다.
- 상수를 고정한 모델(첫 2년으로 한 번만 맞춤)과 비교해 '다시 맞추기'가 도움이 되는지 본다."""
import sys

import numpy as np
import pandas as pd

from . import deep as X


def feats(P):
    U, out, nm = P["U"], [], []
    for k in X.RAW:
        x = P[k]
        for n, y in ((k, x), (k + "~5", X._roll(x, 5, 0)), (k + "~20", X._roll(x, 20, 0)), (k + "~z60", X._roll(x, 60, 2))):
            out.append(np.nan_to_num(X._rank(y, U)).astype("f4")); nm.append(n)
    return np.stack(out, -1), nm


def main(null=0):
    import lightgbm as lgb
    P = X.load()
    ix, U = pd.DatetimeIndex(P["ix"]), P["U"]
    fwd = np.roll(P["fwd"], 437, 0) if null else P["fwd"]
    F, nm = feats(P)
    f = pd.DataFrame(fwd)
    tgt = {h: X._rank(f.rolling(h).sum().shift(1 - h).to_numpy("f4"), U) for h in (1, 5)}
    T, N, K = F.shape
    qs = pd.date_range("2022-01-01", "2026-10-01", freq="QS")
    pred = {(m, h): np.full((T, N), np.nan, "f4") for m in ("고정 회귀", "바뀌는 회귀", "바뀌는 부스팅") for h in (1, 5)}
    day = np.repeat(np.arange(T)[:, None], N, 1)
    for h in (1, 5):
        ok = U & np.isfinite(tgt[h])
        # 능형 회귀: 날마다 XtX, Xty를 쌓아 두고 분기마다 푼다
        XX, Xy = np.zeros((T, K, K), "f4"), np.zeros((T, K), "f4")
        for t in range(T):
            m = ok[t]
            if m.sum() > 12:
                a = F[t][m]; XX[t] = a.T @ a / m.sum(); Xy[t] = a.T @ tgt[h][t][m] / m.sum()
        fixed = None
        for q in qs:
            i, j = ix.searchsorted(q), min(ix.searchsorted(q + pd.DateOffset(months=3)), T)
            last = i - 2 - h - 7
            tr = np.arange(200, last)
            w = .5 ** ((last - tr) / 365)
            b = np.linalg.solve(np.tensordot(w, XX[tr], 1) + .05 * w.sum() * np.eye(K) / 12, w @ Xy[tr])
            fixed = b if fixed is None else fixed
            pred["고정 회귀", h][i:j], pred["바뀌는 회귀", h][i:j] = F[i:j] @ fixed, F[i:j] @ b
            m = ok & (day < last) & (day >= max(200, last - 730))
            g = lgb.train({"objective": "regression", "num_leaves": 15, "learning_rate": .03, "min_data_in_leaf": 400, "feature_fraction": .4, "bagging_fraction": .6, "bagging_freq": 1, "lambda_l2": 50, "verbose": -1, "num_threads": 4, "seed": 1},
                          lgb.Dataset(F[m], tgt[h][m]), 200)
            u = U[i:j]
            z = np.full(u.shape, np.nan, "f4"); z[u] = g.predict(F[i:j][u]); pred["바뀌는 부스팅", h][i:j] = z
            if q == qs[-1]:
                imp = pd.Series(g.feature_importance("gain"), nm).sort_values(ascending=False); print(h, "부스팅이 많이 쓴 것", (imp / imp.sum()).head(12).round(3).to_dict(), flush=True)
    i0 = ix.searchsorted(qs[0]); D = {}
    print("가짜 자료" if null else "진짜 자료", "| 샤프(비용 전 → 후), 연도별 비용 후 수익, 하루 회전")
    for (m, h), p in pred.items():
        s = X._rank(np.where(U, p, np.nan).astype("f4"), U)
        ic = np.nanmean([np.corrcoef(s[t][k], tgt[1][t][k])[0, 1] for t in range(i0, T) if (k := np.isfinite(s[t]) & np.isfinite(tgt[1][t])).sum() > 12])
        for sm in (1, 3, 7, 14):
            g, c, tv = X._score(s, fwd, P["cost"], U, sm); r = pd.Series(g - c, ix)[qs[0]:"2026-11-27"]; D[m, h, sm] = r
            print(f"{m} 목표{h}일 보유~{sm:2d}일 IC {ic:+.3f} {X.sh(g[i0:-3]):5.2f} → {X.sh(r):5.2f} | " + " ".join(f"{y}:{v:+.0%}" for y, v in r.groupby(r.index.year).sum().items()) + f" | {tv[i0:].mean():.2f}", flush=True)
    pd.DataFrame(D).to_pickle(X.OUT / f"model{int(null)}.pkl")
    if not null: pd.to_pickle(pred, X.OUT / "pred.pkl")


if __name__ == "__main__":
    main(len(sys.argv) > 1)
