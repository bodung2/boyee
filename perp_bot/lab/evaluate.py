"""모든 매매법을 돌려 성적·판정·시사점을 만들고 결과 파일(market_dashboard/lab_results.json)에 쌓는다.

판정 규칙(결과를 보기 전에 정함, 매주 같은 규칙으로 다시 매긴다):
- 대표 변형 = 고르는 기간(~2023)에 위험 대비 수익(샤프)이 가장 좋았던 변형. 평가 기간(2024~) 성적은 그 변형만 본다.
- 유망: 평가 기간 t값(샤프 × √년수) ≥ 2, 고르는 기간 샤프 > 0.3, 비용 두 배에도 플러스,
        여러 코인이면 가장 많이 번 코인을 빼도 샤프 > 0.3이고 절반 이상의 코인에서 플러스.
- 관찰: 평가 기간 샤프 > 0.3, 고르는 기간 샤프 > 0(유망 조건 일부만).
- 버림: 그 밖.
- 등록 뒤 90일이 지났는데 등록 뒤 샤프 < −0.5면 한 단계 내린다(유망 → 관찰 → 버림).
"""
from __future__ import annotations

import json
import logging
import math
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import strategies as S
from .engine import SPLIT, TARGET_VOL, Result, stats, vol_scale, year_returns

log = logging.getLogger(__name__)
OUT = Path(__file__).resolve().parents[2] / "data" / "lab" / "results.json"   # 집 PC에만(공개 저장소에 올리지 않음)
WINDOW = {"5m": 288, "15m": 192, "1h": 240, "4h": 240, "1d": 240}
STATUS = {"good": "유망", "watch": "관찰", "drop": "버림"}


def _r(x, n=4):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), n)


def _trim(net: pd.Series, res: Result) -> pd.Series:
    """처음 포지션을 잡은 날부터(지표 준비 기간의 0을 빼고)."""
    ex = res.exposure.reindex(net.index).fillna(0) if len(res.exposure) else (net != 0).astype(float)
    nz = np.flatnonzero((ex.values > 0) | (net.values != 0))
    return net.iloc[nz[0]:] if len(nz) else net.iloc[0:0]


def measure(res: Result, since: str | None = None) -> dict:
    net = _trim(res.net(1.0), res)
    if len(net) < 30:
        return {"ok": False}
    idx = net.index
    gross = res.gross.reindex(idx).fillna(0)
    cost = res.cost.reindex(idx).fillna(0)
    mk = res.net(maker=True).reindex(idx).fillna(0)
    net2 = res.net(2.0).reindex(idx).fillna(0)
    vt, lev = vol_scale(net) if res.vol_target else (net, pd.Series(1.0, index=idx))
    is_, oos = idx < SPLIT, idx >= SPLIT
    m = {"ok": True, "start": f"{idx[0]:%Y-%m-%d}", "end": f"{idx[-1]:%Y-%m-%d}",
         "is": stats(net[is_]), "oos": stats(net[oos]), "all": stats(net),
         "oos_gross": stats(gross[oos]).get("sharpe"), "oos_maker": stats(mk[oos]).get("sharpe"),
         "oos_2x": stats(net2[oos]).get("sharpe"),
         "cost_per_year": float(cost.sum() / max(len(idx) / 365, 1e-9)),
         "vt_oos": stats(vt[oos]), "vt_all": stats(vt), "lev_oos": float(lev[oos].mean()) if oos.any() else None,
         "years_vt": {k: v for k, v in year_returns(vt).items()},
         "exposure": float(res.exposure.reindex(idx).fillna(0).mean()) if len(res.exposure) else None}
    # 코인별
    cb = res.contrib.reindex(idx).fillna(0)
    co = cb[oos].sum()
    co = co[co != 0]
    if len(co) > 1:
        top = co.idxmax()
        pos_sum = co[co > 0].sum()
        m["coins"] = {"n": int(len(co)), "pos": int((co > 0).sum()), "top": top,
                      "top_share": float(co[top] / pos_sum) if pos_sum > 0 else None,
                      "drop_top_sharpe": stats(net[oos] - cb[oos][top]).get("sharpe"),
                      "by_coin": {k: _r(v, 5) for k, v in co.sort_values(ascending=False).items()}}
    m["long_oos"] = float(res.long_pnl.reindex(idx).fillna(0)[oos].sum())
    m["short_oos"] = float(res.short_pnl.reindex(idx).fillna(0)[oos].sum())
    t = res.trades
    if len(t):
        to = t[pd.to_datetime(t["exit"], utc=True) >= SPLIT]
        m["trades"] = {"n": int(len(t)), "n_oos": int(len(to)),
                       "per_year": float(len(t) / max(len(idx) / 365, 1e-9)),
                       "win_oos": float((to["ret"] > 0).mean()) if len(to) else None,
                       "avg_bars": float(t["bars"].mean())}
    if since:
        f = net[idx >= pd.Timestamp(since, tz="UTC")]
        m["fwd"] = {"days": int(len(f)), "ret": float((1 + f).prod() - 1) if len(f) else 0.0,
                    "sharpe": stats(f).get("sharpe") if len(f) >= 20 else None}
    m["_vt"] = vt
    m["vol_target"] = res.vol_target
    return m


def verdict(m: dict) -> tuple[str, list[str]]:
    """판정과 그 이유(조건별 통과 여부)."""
    if not m.get("ok") or not m["oos"]:
        return "drop", ["데이터 부족"]
    o, i = m["oos"], m["is"] or {}
    checks = [
        ("평가 기간 t값 ≥ 2", o.get("t", 0) >= 2),
        ("고르는 기간 샤프 > 0.3", i.get("sharpe", -9) > 0.3),
        ("비용 두 배에도 플러스", (m.get("oos_2x") or -9) > 0),
    ]
    c = m.get("coins")
    if c and c["n"] >= 3:
        checks.append((f"{c['top']} 빼도 샤프 > 0.3", (c.get("drop_top_sharpe") or -9) > 0.3))
        checks.append(("절반 이상 코인에서 플러스", c["pos"] / c["n"] >= 0.5))
    if all(ok for _, ok in checks):
        st = "good"
    elif o.get("sharpe", -9) > 0.3 and i.get("sharpe", -9) > 0:
        st = "watch"
    else:
        st = "drop"
    f = m.get("fwd") or {}
    if f.get("days", 0) >= 90 and (f.get("sharpe") or 0) < -0.5:
        st = {"good": "watch", "watch": "drop"}.get(st, st)
        checks.append(("등록 뒤 90일 샤프 ≥ −0.5", False))
    return st, [("✓ " if ok else "✗ ") + name for name, ok in checks]


def pct(x, d=1):
    return "-" if x is None else f"{x * 100:+.{d}f}%"


def insights(spec: S.Spec, m: dict, variants: list[dict], bench: dict) -> list[str]:
    """숫자에서 바로 읽히는 시사점(매주 자동으로 다시 쓴다)."""
    out = []
    if not m.get("ok"):
        return ["데이터가 부족해 판단 보류"]
    o, i = m["oos"], m["is"] or {}
    osh, ish = o.get("sharpe", 0), i.get("sharpe")
    g, mk = m.get("oos_gross"), m.get("oos_maker")
    if g is not None and g > 0.3 and osh < 0:
        out.append(f"비용 전에는 벌었다(위험 대비 수익 {g:.2f}). 그런데 수수료·미끄러짐으로 1년에 {m['cost_per_year'] * 100:.0f}%를 "
                   f"내서 손해가 됐다. 이 매매법은 비용이 승패를 가른다.")
        if mk is not None and mk > 0.3:
            out.append(f"지정가로 다 체결된다고 치면(수수료 0.015%) 위험 대비 수익 {mk:.2f}. 비용을 줄이면 살아날 여지가 있다.")
    elif m["cost_per_year"] > 0.15:
        out.append(f"사고팔기가 잦아 비용만 1년에 {m['cost_per_year'] * 100:.0f}%(계좌 대비).")
    if ish is not None and ish > 0.8 and osh < ish / 2:
        out.append(f"2023년까지는 좋았지만(샤프 {ish:.2f}) 2024년부터 약해졌다({osh:.2f}). 시장이 바뀌었거나, 과거에 맞춘 결과일 수 있다.")
    elif ish is not None and osh > ish + 0.6 and osh > 0.5:
        out.append(f"최근(2024~)에 더 잘 됐다({ish:.2f} → {osh:.2f}). 최근 장세 덕일 수 있어 등록 뒤 성적으로 확인해야 한다.")
    lo, so = m.get("long_oos", 0), m.get("short_oos", 0)
    if abs(lo) + abs(so) > 0.02:
        if lo > 0 > so:
            out.append(f"평가 기간 이익은 롱에서 나왔고({pct(lo)}) 숏은 손해였다({pct(so)}).")
        elif so > 0 > lo:
            out.append(f"평가 기간 이익은 숏에서 나왔고({pct(so)}) 롱은 손해였다({pct(lo)}). 하락장 덕일 수 있다.")
    c = m.get("coins")
    if c and c["n"] >= 3:
        if c.get("top_share") and c["top_share"] > 0.5 and osh > 0:
            out.append(f"{c['top']} 한 코인이 이익의 {c['top_share'] * 100:.0f}%를 냈다"
                       + (f"(빼면 샤프 {c['drop_top_sharpe']:.2f})." if c.get("drop_top_sharpe") is not None else "."))
        out.append(f"평가 기간 코인 {c['n']}개 중 {c['pos']}개에서 플러스.")
    vs = [v["oos_sharpe"] for v in variants if v.get("oos_sharpe") is not None]
    if len(vs) >= 2:
        pos = sum(1 for v in vs if v > 0)
        if pos == len(vs):
            out.append(f"시험한 변형 {len(vs)}개가 모두 평가 기간 플러스 — 숫자를 바꿔도 통했다.")
        elif pos == 0:
            out.append(f"시험한 변형 {len(vs)}개가 모두 평가 기간 손해 — 숫자 문제가 아니라 방법 자체가 이 시장에서 안 통했다.")
        else:
            out.append(f"변형 {len(vs)}개 중 {pos}개만 평가 기간 플러스 — 숫자에 따라 결과가 갈린다(불안정).")
    if not m.get("vol_target", True):
        v = m.get("vt_oos") or {}
        if v.get("cagr") is not None and (v.get("vol") or 0) >= 0.1:      # 현물(빚 없이)처럼 가격 위험은 그대로인 경우
            out.append(f"빚을 낼 수 없는 현물이라 같은 위험으로 키우지 않고 실제 비중 그대로 쟀다: 평가 기간 1년에 계좌의 {pct(v['cagr'])}, "
                       f"최대 낙폭 {pct(v.get('mdd'), 0)}.")
        elif v.get("cagr") is not None:
            out.append(f"가격 위험을 거의 없앤 대신 수익이 작다: 평가 기간 1년에 계좌의 {pct(v['cagr'])}(배율 없이), 최대 낙폭 {pct(v.get('mdd'), 2)}. "
                       "위험 대비 수익 숫자가 커 보이는 것은 흔들림이 아주 작아서다.")
    vt = m.get("vt_oos") or {}
    if m.get("vol_target", True) and vt.get("mdd") is not None and vt["mdd"] < -0.4:
        out.append(f"같은 위험(연 변동성 {TARGET_VOL * 100:.0f}%)으로 맞춰도 최대 낙폭 {pct(vt['mdd'], 0)} — 실제로 버티기 어렵다.")
    tr = m.get("trades") or {}
    if tr and tr.get("n_oos", 0) < 30:
        out.append(f"평가 기간 거래가 {tr.get('n_oos', 0)}번뿐이라 운일 가능성이 크다.")
    b = bench.get("bm_btc", {}).get("oos_sharpe")
    if b is not None and osh is not None:
        out.append(f"같은 기간 BTC를 그냥 들고 있었을 때 위험 대비 수익 {b:.2f}, 이 매매법 {osh:.2f}.")
    return out


def sample(ctx: S.Ctx, spec: S.Spec, params: dict, res: Result) -> dict | None:
    """화면용 매매 예시: 대표 코인의 최근 구간 가격과 진입·정리 자리."""
    coin = spec.chart_coin
    t = res.trades
    if not coin or not len(t):
        return None
    tf = params.get("tf", spec.tf)
    bars = ctx.bars(tf, (coin,)).get(coin)
    if bars is None:
        return None
    tc = t[t["coin"] == coin].copy()
    if not len(tc):
        return None
    L = WINDOW.get(tf, 240)
    idx = bars.index
    last_exit = pd.to_datetime(tc["exit"].iloc[-1], utc=True)
    end = min(len(idx) - 1, int(idx.searchsorted(last_exit)) + max(5, L // 20))
    start = max(0, end - L)
    win = bars.iloc[start:end + 1]
    t0, t1 = win.index[0], win.index[-1]
    tc = tc[(pd.to_datetime(tc["entry"], utc=True) >= t0) & (pd.to_datetime(tc["exit"], utc=True) <= t1)]
    if len(tc) < 1:
        return None
    pos = {ts: i for i, ts in enumerate(win.index)}
    marks = []
    for _, r in tc.iterrows():
        e, x = pd.Timestamp(r["entry"]), pd.Timestamp(r["exit"])
        if e in pos and x in pos:
            marks.append({"e": pos[e], "x": pos[x], "s": int(r["side"]), "r": _r(r["ret"] * len(res.contrib.columns), 4),
                          "why": r.get("why", "") if isinstance(r.get("why", ""), str) else ""})
    fmt = "%Y-%m-%d" if tf == "1d" else "%m-%d %H:%M"
    return {"coin": coin, "tf": tf, "t": [f"{x:{fmt}}" for x in win.index], "o": [_r(v, 6) for v in win["open"]],
            "h": [_r(v, 6) for v in win["high"]], "l": [_r(v, 6) for v in win["low"]], "c": [_r(v, 6) for v in win["close"]],
            "marks": marks[-40:], "utc": tf != "1d"}


def weekly_curve(vt: pd.Series) -> dict:
    eq = (1 + vt).cumprod()
    w = eq.resample("W-SUN").last().dropna()
    return {"t": [f"{x:%Y-%m-%d}" for x in w.index], "v": [_r(v, 4) for v in w.values]}


def run(ctx: S.Ctx | None = None, only: list[str] | None = None) -> dict:
    ctx = ctx or S.Ctx()
    t0 = time.time()
    bench = {}
    bench_curves = {}
    for key, name, fn in S.BENCHMARKS:
        m = measure(fn(ctx))
        bench[key] = {"name": name, "oos_sharpe": _r((m.get("oos") or {}).get("sharpe"), 3),
                      "is_sharpe": _r((m.get("is") or {}).get("sharpe"), 3),
                      "vt_oos": {k: _r(v) for k, v in (m.get("vt_oos") or {}).items()},
                      "oos_total_raw": _r((m.get("oos") or {}).get("total"))}
        bench_curves[key] = weekly_curve(m["_vt"]) if m.get("ok") else None
    rows = []
    raw: dict[str, pd.Series] = {}
    n_variants = 0
    for spec in S.SPECS:
        if only and spec.key not in only:
            continue
        ts = time.time()
        vars_ = []
        best = None
        for p in spec.grid:
            n_variants += 1
            try:
                res = spec.fn(ctx, **p)
                m = measure(res, spec.since)
            except Exception as e:  # noqa: BLE001  (한 변형이 실패해도 나머지는 계속)
                log.exception("%s %s 실패", spec.key, p)
                m, res = {"ok": False, "error": str(e)[:200]}, None
            v = {"params": p, "label": spec.label(p), "ok": m.get("ok", False),
                 "is_sharpe": _r((m.get("is") or {}).get("sharpe"), 3),
                 "oos_sharpe": _r((m.get("oos") or {}).get("sharpe"), 3),
                 "oos_total": _r((m.get("vt_oos") or {}).get("total")),
                 "oos_mdd": _r((m.get("vt_oos") or {}).get("mdd")),
                 "trades": (m.get("trades") or {}).get("n")}
            vars_.append(v)
            # 대표 변형: 고르는 기간 샤프가 가장 좋은 것. 단 고르는 기간 거래가 20번 미만이면 뒤로 미룬다(몇 번 운 좋은 거래로 뽑히지 않게).
            n_is = ((m.get("trades") or {}).get("n", 0) - (m.get("trades") or {}).get("n_oos", 0)) if m.get("ok") else 0
            score = ((m.get("is") or {}).get("sharpe") or -9) - (100 if n_is < 20 else 0) if m.get("ok") else None
            v["is_trades"] = n_is
            if m.get("ok") and (best is None or score > best[0]):
                best = (score, p, m, res)
        if best is None:
            rows.append({"key": spec.key, "ok": False, "variants": vars_})
            continue
        _, p, m, res = best
        st, checks = verdict(m)
        row = {
            "key": spec.key, "family": spec.family, "name": spec.name, "tf": spec.tf, "universe": spec.universe,
            "summary": spec.summary, "rules": spec.rules, "ideas": spec.ideas, "since": spec.since, "ok": True,
            "chosen": spec.label(p), "params": p, "status": st, "status_name": STATUS[st], "checks": checks,
            "start": m["start"], "end": m["end"],
            "is": {k: _r(v) for k, v in (m["is"] or {}).items()}, "oos": {k: _r(v) for k, v in (m["oos"] or {}).items()},
            "oos_gross": _r(m.get("oos_gross"), 3), "oos_maker": _r(m.get("oos_maker"), 3), "oos_2x": _r(m.get("oos_2x"), 3),
            "cost_per_year": _r(m.get("cost_per_year")), "vt_oos": {k: _r(v) for k, v in (m.get("vt_oos") or {}).items()},
            "vt_all": {k: _r(v) for k, v in (m.get("vt_all") or {}).items()}, "lev_oos": _r(m.get("lev_oos"), 2),
            "years": {k: _r(v) for k, v in m.get("years_vt", {}).items()}, "exposure": _r(m.get("exposure"), 3),
            "coins": m.get("coins"), "long_oos": _r(m.get("long_oos")), "short_oos": _r(m.get("short_oos")),
            "trades": {k: _r(v, 3) for k, v in (m.get("trades") or {}).items()} or None,
            "fwd": m.get("fwd"), "variants": vars_, "curve": weekly_curve(m["_vt"]),
            "vol_target": res.vol_target if res is not None else True,
        }
        row["insights"] = insights(spec, m, vars_, bench)
        try:
            row["sample"] = sample(ctx, spec, p, res)
        except Exception:  # noqa: BLE001
            log.exception("%s 예시 실패", spec.key)
            row["sample"] = None
        rows.append(row)
        raw[spec.key] = res.net(1.0)
        log.info("%s %.0f초 → %s (OOS 샤프 %s)", spec.key, time.time() - ts, STATUS[st], row["oos"].get("sharpe"))
    oos_years = max((r["oos"].get("years") or 0) for r in rows if r.get("ok")) if rows else 0
    combo = combine(rows, raw)
    try:
        from . import notes
    except Exception:  # noqa: BLE001
        notes = None
    for r in rows:
        if r.get("ok") and notes is not None:
            r["notes"] = notes.NOTES.get(r["key"], [])
            r["ideas"] = list(r.get("ideas") or []) + [t for t in getattr(notes, "IDEAS", {}).get(r["key"], [])
                                                       if t not in (r.get("ideas") or [])]
    out = {
        "updated": pd.Timestamp.now(tz="Asia/Seoul").strftime("%Y-%m-%d %H:%M"),
        "split": f"{SPLIT:%Y-%m-%d}", "target_vol": TARGET_VOL, "n_variants": n_variants,
        "luck": {"single": _r(2 / math.sqrt(oos_years), 2) if oos_years else None,
                 "best_of": _r(math.sqrt(2 * math.log(max(len(rows), 2))) / math.sqrt(oos_years), 2) if oos_years else None,
                 "n": len(rows), "oos_years": _r(oos_years, 2)},
        "families": [{"key": k, "name": n, "desc": d} for k, n, d in S.FAMILIES],
        "benchmarks": bench, "bench_curves": bench_curves, "strategies": rows,
        "seconds": round(time.time() - t0),
        "combo": combo,
    }
    out["headline"] = headline(out)
    out["family_notes"] = family_notes(out)
    if notes is not None:
        out["memo"] = {"date": notes.MEMO_DATE, "lines": notes.MEMO}
        out["next"] = notes.NEXT
        for k, v in notes.FAMILY.items():
            out["family_notes"][k] = (out["family_notes"].get(k, "") + " " + v).strip()
    return out


def combine(rows: list[dict], raw: dict[str, pd.Series]) -> dict | None:
    """고르는 기간(~2023)에 샤프 0.5 넘은 매매법을 모두 같은 위험으로 맞춰 섞으면?(고를 때 2024년 이후는 안 봄)"""
    pick = [r for r in rows if r.get("ok") and (r["is"].get("sharpe") or 0) > 0.5 and r["key"] in raw
            and sum(1 for v in r["variants"] if v.get("is_trades", 0) >= 20) > 0]
    if len(pick) < 2:
        return None
    parts = {}
    for r in pick:
        net = raw[r["key"]]
        # 차익거래(펀딩 받기)는 변동성이 거의 없어 위험을 맞추면 배율이 상한까지 오른다 → 원래 크기 그대로 넣는다
        parts[r["key"]] = vol_scale(net)[0] if r.get("vol_target", True) else net
    df = pd.concat(parts, axis=1)
    # 자료가 늦게 시작하는 매매법(하이퍼리퀴드 등)은 시작한 날부터 합류한다. 그 전 날짜는 비워 평균에서 뺀다.
    for k, sr in parts.items():
        df.loc[df.index > sr.index[0], k] = df.loc[df.index > sr.index[0], k].fillna(0.0)
    live = df.notna().sum(axis=1)
    df = df[live >= 2]
    mix = df.mean(axis=1)
    vt, lev = vol_scale(mix)
    oos = vt.index >= SPLIT
    corr = df[oos].fillna(0.0).corr().values
    avg_corr = float((corr.sum() - len(corr)) / (len(corr) ** 2 - len(corr))) if len(corr) > 1 else None
    return {"members": [{"key": r["key"], "name": r["name"]} for r in pick],
            "is": {k: _r(v) for k, v in stats(vt[~oos]).items()}, "oos": {k: _r(v) for k, v in stats(vt[oos]).items()},
            "avg_corr": _r(avg_corr, 2), "curve": weekly_curve(vt), "years": {k: _r(v) for k, v in year_returns(vt).items()},
            "member_oos": {r["key"]: r["oos"].get("sharpe") for r in pick}}


def josa(word: str, with_final: str, without: str) -> str:
    """앞말의 마지막 한글 글자에 받침이 있으면 with_final(이·은·을), 없으면 without(가·는·를)."""
    for ch in reversed(word):
        if "가" <= ch <= "힣":
            return with_final if (ord(ch) - 0xAC00) % 28 else without
    return with_final


def headline(res: dict) -> list[str]:
    S_ = [r for r in res["strategies"] if r.get("ok")]
    if not S_:
        return []
    cnt = {k: sum(1 for r in S_ if r["status"] == k) for k in STATUS}
    out = [f"매매법 {len(S_)}개(시험한 변형 {res['n_variants']}개)를 2020년부터의 실제 시세·비용·펀딩비로 검증했다: "
           f"유망 {cnt['good']}개 · 관찰 {cnt['watch']}개 · 버림 {cnt['drop']}개."]
    top = sorted(S_, key=lambda r: -(r["oos"].get("sharpe") or -99))[:4]
    b = res["benchmarks"].get("bm_btc", {}).get("oos_sharpe")
    def one(r):
        t = f"{r['name']} {r['oos'].get('sharpe'):.2f}"
        if not r.get("vol_target", True) and r["oos"].get("cagr") is not None and (r["oos"].get("vol") or 0) < 0.1:
            t += f"(가격 위험 없는 차익, 1년 {r['oos']['cagr'] * 100:.1f}%)"
        return t
    out.append("평가 기간(2024~) 위험 대비 수익 상위: " + ", ".join(one(r) for r in top)
               + (f" (BTC 그냥 들고 있기 {b:.2f})." if b is not None else "."))
    fam = {}
    for r in S_:
        fam.setdefault(r["family"], []).append(r["oos"].get("sharpe") or 0)
    names = {f["key"]: f["name"] for f in res["families"]}
    worst = min(fam, key=lambda k: float(np.median(fam[k])))
    best = max(fam, key=lambda k: float(np.median(fam[k])))
    out.append(f"종류별로 보면 '{names[best]}'{josa(names[best], '이', '가')} 가장 낫고(평가 기간 샤프 중간값 {np.median(fam[best]):.2f}), "
               f"'{names[worst]}'{josa(names[worst], '이', '가')} 가장 나빴다({np.median(fam[worst]):.2f}).")
    c = res.get("combo")
    if c and c.get("oos"):
        out.append(f"고르는 기간에 좋았던 {len(c['members'])}개를 같은 위험으로 섞으면 평가 기간 샤프 {c['oos'].get('sharpe'):.2f}, "
                   f"최대 낙폭 {pct(c['oos'].get('mdd'), 0)}(서로 상관 평균 {c.get('avg_corr')}).")
    return out


def family_notes(res: dict) -> dict:
    out = {}
    for f in res["families"]:
        xs = [r for r in res["strategies"] if r.get("ok") and r["family"] == f["key"]]
        if not xs:
            continue
        best = max(xs, key=lambda r: r["oos"].get("sharpe") or -99)
        med = float(np.median([r["oos"].get("sharpe") or 0 for r in xs]))
        out[f["key"]] = f"평가 기간 샤프 중간값 {med:.2f}, 가장 나은 것은 '{best['name']}'({best['oos'].get('sharpe'):.2f})."
    return out


def merge_history(new: dict, old: dict | None) -> dict:
    """지난 결과와 비교해 판정이 바뀐 것·새로 등록된 것을 기록하고, 주간 기록을 쌓는다."""
    old = old or {}
    prev = {r["key"]: r for r in old.get("strategies", []) if r.get("ok")}
    logs = list(old.get("log", []))
    day = new["updated"][:10]
    if not prev:  # 맨 처음 계산: 33줄을 다 쓰지 않고 한 줄로
        ok = [r for r in new["strategies"] if r.get("ok")]
        cnt = {k: sum(1 for r in ok if r["status"] == k) for k in STATUS}
        logs.append({"date": day, "key": "", "kind": "new",
                     "text": f"처음 계산: 매매법 {len(ok)}개 등록 — 유망 {cnt['good']} · 관찰 {cnt['watch']} · 버림 {cnt['drop']}"})
    for r in new["strategies"]:
        if not r.get("ok") or not prev:
            continue
        p = prev.get(r["key"])
        if p is None:
            logs.append({"date": day, "key": r["key"], "kind": "new",
                         "text": f"새로 등록: {r['name']} — 첫 판정 '{r['status_name']}'"})
        elif p.get("status") != r["status"]:
            logs.append({"date": day, "key": r["key"], "kind": "status",
                         "text": f"{r['name']}: '{p.get('status_name')}' → '{r['status_name']}' "
                                 f"(평가 기간 샤프 {p.get('oos', {}).get('sharpe')} → {r['oos'].get('sharpe')})"})
        elif p.get("chosen") != r["chosen"]:
            logs.append({"date": day, "key": r["key"], "kind": "variant",
                         "text": f"{r['name']}: 대표 변형 {p.get('chosen')} → {r['chosen']}"})
    hist = [h for h in old.get("history", []) if h.get("date") != day]
    hist.append({"date": day, "s": {r["key"]: [r["oos"].get("sharpe"), (r.get("fwd") or {}).get("ret"), r["status"]]
                                    for r in new["strategies"] if r.get("ok")}})
    new["log"] = logs[-300:]
    new["history"] = hist[-160:]
    return new


def summary_text(res: dict) -> str:
    """텔레그램·콘솔용 요약: 결론 몇 줄 + 이번에 바뀐 것."""
    lines = [f"[전략 실험실] {res['updated']} 다시 계산"] + ["· " + t for t in res.get("headline", [])]
    day = res["updated"][:10]
    ch = [x["text"] for x in res.get("log", []) if x.get("date") == day and x.get("kind") != "new"]
    if ch:
        lines.append("이번에 바뀐 것:")
        lines += ["· " + t for t in ch[:10]]
    lines.append("과거 검증 결과이며 매매 신호가 아닙니다.")
    return "\n".join(lines)


def save(res: dict, path: Path = OUT) -> Path:
    old = None
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            old = None
    res = merge_history(res, old)
    for r in res["strategies"]:
        r.pop("_vt", None)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(res, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return path
