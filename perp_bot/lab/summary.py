"""투자 웹앱 '🧪 전략 실험실' 탭용 요약(lab_summary.json). 집 PC가 내 드라이브에만 올린다(공유 안 함).

    python -m market_dashboard lab --upload      # 실험실 화면(strategy_lab.html)과 함께 이 요약도 올린다

담는 것: 매매법마다 판정·평가 기간 성적·작은 수익 곡선·해석 몇 줄·자동 투자로 채택할 수 있는지(없으면 이유),
기본 전략 3개(장세 따라 바꾸기 등) 설명, 깊은 검증(하이퍼리퀴드 재검증·역발상·프랙탈 패턴) 메모.
과거 검증 결과이며 매매 신호가 아니다.
"""
from __future__ import annotations

import json
from pathlib import Path

DRIVE_FILE = "lab_summary.json"
DRIVE_STATE = Path(__file__).resolve().parents[2] / "data" / "lab" / "drive_lab_summary.json"


def _thin(curve: dict | None, n: int = 80) -> dict | None:
    """주간 수익 곡선을 n개 점 남짓으로 줄인다(처음·끝은 꼭 남김)."""
    if not curve or not curve.get("v"):
        return None
    t, v = curve["t"], curve["v"]
    step = max(1, len(v) // n)
    idx = list(range(0, len(v), step))
    if idx[-1] != len(v) - 1:
        idx.append(len(v) - 1)
    return {"t": [t[i] for i in idx], "v": [v[i] for i in idx]}


def build(res: dict) -> dict:
    from .. import multi
    from . import notes
    fam = {f["key"]: f["name"] for f in res.get("families", [])}
    rows = []
    for r in res.get("strategies", []):
        if not r.get("ok"):
            continue
        vt = r.get("vt_oos") or {}
        o = r.get("oos") or {}
        rows.append({
            "key": r["key"], "name": r["name"], "family": r.get("family"), "family_name": fam.get(r.get("family"), ""),
            "tf": r.get("tf"), "status": r.get("status"), "status_name": r.get("status_name"),
            "summary": r.get("summary"), "rules": (r.get("rules") or [])[:4], "chosen": r.get("chosen"),
            "sharpe": o.get("sharpe"), "t": o.get("t"), "is_sharpe": (r.get("is") or {}).get("sharpe"),
            "cagr": vt.get("cagr"), "mdd": vt.get("mdd"), "total": vt.get("total"),
            "cost_per_year": r.get("cost_per_year"), "years": r.get("years") or {},
            "win": ((r.get("trades") or {}).get("win_oos")), "trades_per_year": (r.get("trades") or {}).get("per_year"),
            "checks": r.get("checks") or [], "notes": (r.get("notes") or [])[:3], "insights": (r.get("insights") or [])[:3],
            "curve": _thin(r.get("curve")), "fwd": r.get("fwd"),
            "adoptable": multi.known(r["key"]), "why_not": multi.why_not(r["key"]),
        })
    order = {"good": 0, "watch": 1, "drop": 2}
    rows.sort(key=lambda x: (order.get(x["status"], 3), -(x["sharpe"] if x["sharpe"] is not None else -9)))
    builtin = [{"key": k, "name": s.name, "desc": s.desc, "adoptable": True, "explain": multi.explain(k)}
               for k, s in multi.STRATS.items()]
    deep = [{"title": "하이퍼리퀴드에서 다시 보기·전략 섞기", "lines": list(getattr(notes, "MULTI", []))},
            {"title": "역발상·달력 효과 10종", "lines": list(getattr(notes, "CONTRA", []))},
            {"title": "프랙탈·차트 꼴·닮은 꼴 찾기 14종", "lines": list(getattr(notes, "PATTERNS", []))},
            {"title": "수학 모델로 가격 예측 9종(회귀·칼만·PCA·HMM·GARCH·푸리에·엔트로피)", "lines": list(getattr(notes, "MODELS", []))},
            {"title": "수학 모델 × 지금 전략 융합 25가지 → 전략4(최소 분산 섞기)", "lines": list(getattr(notes, "FUSION", []))},
            {"title": "도박형·초단타·마틴·3~4시간 스윙·차익 검토", "lines": list(getattr(notes, "GAMBLE", []))},
            {"title": "빗썸 현물: 틱 띠기 실측·현물 전략4", "lines": list(getattr(notes, "SPOT", []))}]
    cnt = {k: sum(1 for r in rows if r["status"] == k) for k in order}
    return {"updated": res.get("updated"), "split": res.get("split"), "luck": res.get("luck"),
            "headline": res.get("headline", []), "memo": (res.get("memo") or {}).get("lines", []),
            "families": res.get("families", []), "counts": cnt, "strategies": rows, "builtin": builtin,
            "deep": [d for d in deep if d["lines"]],
            "memo_date": (res.get("memo") or {}).get("date"), "combo": _combo(res.get("combo"))}


def _combo(c: dict | None) -> dict | None:
    """유망 매매법 묶음(같은 위험으로 섞기) 성적: 구성, 고르는 기간·평가 기간 숫자, 연도별, 줄인 곡선."""
    if not c:
        return None
    return {"members": c.get("members", []), "is": c.get("is"), "oos": c.get("oos"), "avg_corr": c.get("avg_corr"),
            "years": c.get("years") or {}, "member_oos": c.get("member_oos") or {}, "curve": _thin(c.get("curve"))}


def upload(path: Path, state: Path = DRIVE_STATE, **kw) -> str | None:
    if not path.exists():
        return None
    from quest_board import drive
    data = build(json.loads(path.read_text(encoding="utf-8")))
    return drive.put(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), DRIVE_FILE,
                     "application/json", state, **kw)
