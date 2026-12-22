"""행발 엑셀(한셀 저장본 포함)에서 문장 은행을 뽑아 index.html의 BANK 블록을 다시 쓴다.

    python haengbal/build_bank.py 행발.xlsx                # 문장 은행만 갱신(학생 이름은 넣지 않음)
    python haengbal/build_bank.py 행발.xlsx --pool 평어풀.xlsx
                                                            # 자율·동아리·진로·교과를 새 평어풀로(교과는 학기·과목·평가요소별)
    python haengbal/build_bank.py 행발.xlsx --year 2024 --backup out.json
                                                            # 그 해 학생별 배치를 웹페이지 '백업 불러오기'용 파일로

openpyxl은 한셀 파일의 스타일 표를 못 읽어 실패하므로 XML을 직접 읽는다.
학생 이름·배치는 개인정보라 저장소(index.html)에는 절대 넣지 않고 --backup 파일로만 내보낸다.
"""
import json
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RNS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
HERE = Path(__file__).resolve().parent
START, END = "/*BANK-START*/", "/*BANK-END*/"


def read_book(path):
    z = zipfile.ZipFile(path)
    ss = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(NS + "si"):
            ss.append("".join(t.text or "" for t in si.iter(NS + "t")))
    rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
    sheets = {}
    for s in ET.fromstring(z.read("xl/workbook.xml")).iter(NS + "sheet"):
        target = rels[s.get(RNS + "id")].lstrip("/")
        target = target if target.startswith("xl/") else "xl/" + target
        grid = {}
        for c in ET.fromstring(z.read(target)).iter(NS + "c"):
            m = re.match(r"([A-Z]+)(\d+)", c.get("r"))
            v = c.find(NS + "v")
            val = v.text if v is not None else None
            if c.get("t") == "s" and val is not None:
                val = ss[int(val)]
            elif c.get("t") == "inlineStr":
                val = "".join(t.text or "" for t in c.iter(NS + "t"))
            if val is None or not str(val).strip():
                continue
            grid.setdefault(int(m.group(2)), {})[m.group(1)] = str(val).strip()
        sheets[s.get("name")] = grid
    return sheets


def is_sentence(t):
    # '책임'처럼 짧은 머리글이 '-임'으로 끝나도 문장으로 보지 않도록, 짧으면 마침표가 있어야 문장
    return len(t) >= 20 or t.endswith((".", ",")) or (len(t) >= 8 and t.endswith(("함", "음", "임", "됨")))


# 맞춤법·띄어쓰기 교정표(2026-12 전체 검토). 원본 엑셀은 그대로 두고 뽑을 때 고친다.
# 이미 학생에게 넣은 옛 문장은 화면이 FIXMAP(옛 문장 → 고친 문장)으로 자동으로 바꾼다.
FIXES = [
    (r"함으로서", "함으로써"), (r"하고자하", "하고자 하"), (r"(할|을)만한", r"\1 만한"),
    (r"바탕으로한", "바탕으로 한"), (r"(조리|관심|끈기|책임감|심도|비중|포용력|성의|자신)있", r"\1 있"),
    (r"가지고있", "가지고 있"), (r"리더쉽", "리더십"), (r"리더십있는", "리더십 있는"),
    (r"잘 하", "잘하"), (r"잘 할", "잘할"), (r"잘 함", "잘함"), (r"(배려|위)할줄", r"\1할 줄"),
    (r"타에 모범", "타의 모범"), (r"꿰뚤어보", "꿰뚫어 보"), (r"전교과", "전 교과"), (r"전과목", "전 과목"),
    (r"상식의 풍부", "상식이 풍부"), (r"학기초", "학기 초"), (r"포기 하지", "포기하지"), (r"포기하지않", "포기하지 않"),
    (r"향상 되", "향상되"), (r"시간안에", "시간 안에"), (r"(성취도|동성) 뿐 아니라", r"\1뿐 아니라"),
    (r"풍부나 ", "풍부하나 "), (r"분수의 소수의", "분수와 소수의"), (r"방학동안", "방학 동안"),
    (r"지필평가시", "지필 평가 시"), (r"(그리|내|표현하)는데 ", r"\1는 데 "), (r"꾸준한 노력하는", "꾸준히 노력하는"),
    (r"함께 하길", "함께하길"), (r"함께 할 때", "함께할 때"), (r"투터움", "두터움"), (r"확실히하며", "확실히 하며"),
    (r"사고 할 수", "사고할 수"), (r"(힘써|길러)야 겠음", r"\1야겠음"), (r"대화중에", "대화 중에"), (r"딴 짓", "딴짓"),
    (r"가지다면", "가진다면"), (r"발표활동시", "발표 활동 시"), (r"매일 매일", "매일매일"), (r"찬구들", "친구들"),
    (r"배어있", "배어 있"), (r"몸에 배여", "몸에 배어"), (r"정정 당당", "정정당당"), (r"함양 한다면", "함양한다면"),
    (r"이점을 신경", "이 점을 신경"), (r"생각하주는", "생각해 주는"), (r"책임감을을", "책임감을"), (r"복돋", "북돋"),
    (r"꺼려하는", "꺼리는"), (r"앞장 서서", "앞장서서"), (r"헛점", "허점"), (r"있는만큼", "있는 만큼"),
    (r"확인 하는", "확인하는"), (r"활동 함\.", "활동함."), (r"초등학생 답지", "초등학생답지"),
    (r"사회 현상에 전반에", "사회 현상 전반에"), (r"표한함", "표현함"), (r"것을히 구분", "것을 구분"),
    (r"유지할 줄 암\.", "유지할 줄 앎."), (r"두려움 보다는", "두려움보다는"), (r"말 한 것", "말한 것"),
    (r"소홀이", "소홀히"), (r"다정 다감", "다정다감"), (r"(생활|습관)화 함", r"\1화함"),
    (r"한자 한자 또박 또박", "한 자 한 자 또박또박"), (r"한자 한자 성의", "한 자 한 자 성의"),
    (r"친구들간의", "친구들 간의"), (r"친구간에", "친구 간에"), (r"차명하며", "참여하며"), (r"^또한,? ", ""),
    (r"참여는 태도", "참여하는 태도"), (r"적으나기회", "적으나 기회"), (r"되어있", "되어 있"), (r"워험성", "위험성"),
    (r"당함량", "당 함량"), (r"(연결|연관)지", r"\1 지"), (r"도출되었지 ", "도출되었는지 "),
    (r"인구 교통 산업", "인구, 교통, 산업"), (r"예절알기", "예절 알기"), (r"부풀어오르", "부풀어 오르"),
    (r"용기보다 넘칠", "용기 밖으로 넘칠"), (r"결과값|결과 값", "결괏값"), (r"고인 물에서 가늘고", "고인 물에 살며 가늘고"),
    (r"음악 백조에서", "음악 '백조'에서"), (r"소리와 장면으로 소리로", "장면을 소리로"),
    (r"높낮이 세기 길이", "높낮이, 세기, 길이"), (r"도입과 전개 반복", "도입, 전개, 반복"), (r"높낮이 속도 방향", "높낮이, 속도, 방향"),
    (r"세기를 변화를 주며", "세기에 변화를 주며"), (r"멀리서의 소리와 가까이의 소리", "먼 곳의 소리와 가까운 곳의 소리"),
    (r"여러가지", "여러 가지"), (r"인상깊", "인상 깊"), (r"마음과 생각을 생각하며", "마음과 생각을 헤아리며"),
    (r"박자가 빠르고 동요도", "박자가 빠른 동요도"), (r"가지게 되었다\.", "가지게 되었음."), (r"방법을 배웠다\.", "방법을 배움."),
    (r"더욱 발전한 것으로 생각됨", "더욱 발전할 것으로 생각됨"), (r"모둠 학습에 수업에", "모둠 학습과 수업에"),
    (r"친구들과 관계가 충돌이 있는", "친구들과 충돌이 있는"), (r"교우관계가 원만하고,$", "교우관계가 원만함."),
    (r"이해\(의사결정능력\)말을 조리 있게 잘하며", "이해하며, 말을 조리 있게 잘하고"),
    (r"\.(?=[가-힣])", ". "),
]


def fix(t, end=True):
    for a, b in FIXES:
        t = re.sub(a, b, t)
    if end and re.search(r"[가-힣]$", t) and len(t) >= 20:  # 마침표 빠진 문장
        t += "."
    return t


FIXMAP = {}


def fix_name(t):
    """묶음·평가요소 이름(마침표 없음). 바뀌면 FIXMAP에 남겨 학생별 키워드도 따라 바뀌게 한다."""
    t = clean(t, raw=True)
    f = fix(t, end=False)
    if f != t:
        FIXMAP[t] = f
    return f


def clean(t, raw=False):
    t = re.sub(r"\s+", " ", t.lstrip("‣").strip())
    if raw:
        return t
    f = fix(t)
    if f != t:
        FIXMAP[t] = f
    return f


def column_bank(grid, col, header_col=None, skip_numbers=True):
    """한 열에 '머리글 → 문장들'이 이어지는 시트. header_col이 있으면 그 열 값이 머리글."""
    cats, cur = [], None
    for r in sorted(grid):
        row = grid[r]
        if header_col and row.get(header_col) and not re.fullmatch(r"-?\d+", row[header_col]):
            if cur is not None and not cur["items"] and row.get(col) is None:
                cur["cat"] += " " + row[header_col]  # 병합 셀이 여러 줄로 쪼개진 머리글
            elif cur is not None and len(cur["items"]) == 1 and len(row[header_col]) <= 4:
                cur["cat"] += " " + row[header_col]
            else:
                cur = {"cat": row[header_col], "items": []}
                cats.append(cur)
        t = row.get(col)
        if not t:
            continue
        if not header_col and not is_sentence(t):
            cur = {"cat": fix_name(t), "items": []}
            cats.append(cur)
            continue
        t = re.sub(r"^\d+\.\s*", "", clean(t))
        if cur is None:
            cur = {"cat": "기타", "items": []}
            cats.append(cur)
        if t not in cur["items"]:
            cur["items"].append(t)
    return [c for c in cats if c["items"]]


def subject_bank(grid):
    """교과발달: [과목, 단원, 개수, 문장] 4열 묶음이 옆으로 반복된다(B~D, L~N, Y~AA, AM~AO)."""
    def col_idx(c):
        n = 0
        for ch in c:
            n = n * 26 + ord(ch) - 64
        return n

    def col_name(n):
        s = ""
        while n:
            n, r = divmod(n - 1, 26)
            s = chr(65 + r) + s
        return s

    cats = []
    for r in sorted(grid):
        for c, v in grid[r].items():
            if v in ("국어", "도덕", "음악", "실과", "사회", "수학", "과학", "영어", "미술", "체육"):
                i = col_idx(c)
                unit_col, text_col = col_name(i + 1), col_name(i + 2)
                cur = None
                for rr in sorted(grid):
                    if rr < r:
                        continue
                    row = grid[rr]
                    u = row.get(unit_col)
                    if u and not re.fullmatch(r"\d+", u):
                        cur = {"cat": f"{v} {u}", "items": []}
                        cats.append(cur)
                    t = row.get(text_col)
                    if t and cur and is_sentence(t) and not re.fullmatch(r"\d+", t):
                        cur["items"].append(clean(t))
    return [c for c in cats if c["items"]]


SUBJECTS = ["국어", "사회", "도덕", "수학", "과학", "음악", "미술", "영어", "체육", "실과"]
# 평어풀에 평가요소 줄이 없는 블록은 평가계획(2026 4학년 2학기)의 평가요소 이름으로 채운다
PLAN_NAMES = {(2, "과학"): ["생물의 먹고 먹히는 관계 알아보기", "압력에 따른 기체의 부피 변화 알아보기", "기후변화 대응 방법 소개하기"]}


def pool_units(grid, subj):
    """과목 시트: [1학기] 영역 줄 → 평가요소 줄 → 번호별 평어, 다음 블록이 2학기. '합치기' 열은 뺀다."""
    units, blocks, cur, sem = [], [], None, 0
    rows = sorted(grid)
    for r in rows:
        row = grid[r]
        a = row.get("A", "").replace(" ", "")
        if a == "영역":
            sem += 1
            cols = [c for c in sorted(row, key=lambda c: (len(c), c)) if c != "A" and "합치기" not in row[c]]
            cur = {"sem": sem, "cols": cols, "area": {c: row[c] for c in cols}, "name": {}, "items": {c: [] for c in cols}}
            blocks.append(cur)
            continue
        if cur is None:
            continue
        if a.startswith("평가요소"):
            for c in cur["cols"]:
                if row.get(c) and "합치기" not in row[c]:
                    cur["name"][c] = fix_name(row[c])
            continue
        if a in ("1학기", "2학기"):
            continue
        for c in cur["cols"]:
            t = row.get(c)
            if t and is_sentence(t):
                t = clean(t)
                if t not in cur["items"][c]:
                    cur["items"][c].append(t)
    for b in blocks:
        plan = PLAN_NAMES.get((b["sem"], subj), [])
        for i, c in enumerate(b["cols"]):
            name = b["name"].get(c) or (plan[i] if i < len(plan) else b["area"][c])
            units.append({"id": f"{b['sem']}-{subj}-{i + 1}", "sem": b["sem"], "subj": subj, "idx": i + 1,
                          "area": b["area"][c], "name": name,
                          "cat": f"{b['sem']}학기 {subj} {i + 1}. {name}", "items": b["items"][c]})
    return units


def pool_areas(pool):
    """새 평어풀 엑셀: 과목 시트 + 자율활동(평어) + 동아리 + 진로."""
    units = []
    for subj in SUBJECTS:
        if subj in pool:
            units += pool_units(pool[subj], subj)
    # 자율: C열 주제(번호 줄) 아래 D열 평어들. 아래쪽 옛 형식(C열 머리글 + 번호 문장)도 읽는다
    ja, cur = [], None
    for r, row in sorted(pool.get("자율활동(평어)", {}).items()):
        if r == 1:
            continue
        topic = row.get("C")
        if topic and (row.get("A", "").isdigit() or not is_sentence(topic)):
            name = clean(topic)
            cur = next((x for x in ja if x["cat"].replace(" ", "") == name.replace(" ", "")), None)
            if cur is None:  # 같은 주제가 다시 나오면 한 묶음으로 합친다
                cur = {"cat": name, "items": []}
                ja.append(cur)
            topic = None
        for t in (row.get("D"), topic):
            if t and is_sentence(t) and cur is not None:
                t = re.sub(r"^\d+\.\s*", "", clean(t))
                if t not in cur["items"]:
                    cur["items"].append(t)
    # 동아리: 학기 줄 → 열 머리글(매우 잘함/노력 요함 …) → 문장
    dg, sem, heads = [], "", {}
    for r, row in sorted(pool.get("동아리", {}).items()):
        a = row.get("A", "")
        if a in ("1학기", "2학기"):
            sem, heads = a, {}
            continue
        if not heads and all(len(v) < 12 for v in row.values()):  # '매우 잘함' 같은 짧은 열 머리글
            heads = {c: f"{sem} {v}".strip() for c, v in row.items()}
            for h in heads.values():
                dg.append({"cat": h, "items": []})
            continue
        if not heads:  # 열 머리글 없이 바로 문장이 오는 학기
            heads = {"A": sem or "동아리"}
            dg.append({"cat": heads["A"], "items": []})
        for c, t in row.items():
            if c in heads and is_sentence(t):
                next(x for x in dg if x["cat"] == heads[c])["items"].append(clean(t))
    # 진로: 첫 줄이 학기 이름(A=1학기, G=2학기)
    jr, heads = [], {}
    for r, row in sorted(pool.get("진로", {}).items()):
        if not heads:
            heads = {c: v for c, v in row.items()}
            jr = [{"cat": v, "items": []} for v in heads.values()]
            continue
        for c, t in row.items():
            if c in heads and is_sentence(t):
                next(x for x in jr if x["cat"] == heads[c])["items"].append(clean(t))
    gg_cats = [{"cat": u["cat"], "items": u["items"]} for u in units]
    meta = [{k: u[k] for k in ("id", "sem", "subj", "idx", "area", "name", "cat")} for u in units]
    return ([c for c in ja if c["items"]], [c for c in dg if c["items"]], [c for c in jr if c["items"]], gg_cats, meta)


def build(sheets, pool=None):
    hb = column_bank(sheets["행발기준"], "H")
    extra = [clean(row["C"]) for _, row in sorted(sheets.get("추가문장풀", {}).items()) if row.get("C")]
    if extra:
        hb.append({"cat": "추가문장풀(완성 예시)", "items": extra})
    areas = [
        {"id": "hb", "name": "행동특성 및 종합의견", "limit": 1500, "target": 6, "cats": hb},
        {"id": "ja", "name": "자율활동", "limit": 1500, "target": 3, "cats": column_bank(sheets["자율활동"], "H")},
        {"id": "dg", "name": "동아리활동", "limit": 1500, "target": 2, "cats": column_bank(sheets["동아리"], "B")},
        {"id": "jr", "name": "진로활동", "limit": 1500, "target": 2, "cats": column_bank(sheets["진로"], "C", header_col="B")},
        {"id": "gg", "name": "교과발달", "limit": 1500, "target": 3, "cats": subject_bank(sheets["교과발달"])},
    ]
    if pool:
        ja, dg, jr, gg, units = pool_areas(pool)
        by = {a["id"]: a for a in areas}
        by["ja"]["cats"], by["dg"]["cats"], by["jr"]["cats"], by["gg"]["cats"] = ja, dg, jr, gg
        by["gg"]["units"] = units  # 교과 평가요소(학기·과목·순서) — 평가 입력과 자동 배치가 쓴다
    extra = HERE / "extra_bank.json"   # 문장 보강분(엑셀에 없는 문장): 묶음별로 덧붙인다
    if extra.exists():
        add = json.loads(extra.read_text(encoding="utf-8"))
        by = {a["id"]: a for a in areas}
        for aid, cats in add.items():
            if aid.startswith("_") or aid not in by:
                continue
            for cat, items in cats.items():
                c = next((x for x in by[aid]["cats"] if x["cat"] == cat), None)
                if c is None:
                    c = {"cat": cat, "items": []}
                    by[aid]["cats"].append(c)
                have = {t for x in by[aid]["cats"] for t in x["items"]}
                for t in items:
                    t = clean(t)
                    if t not in have:
                        c["items"].append(t)
                        have.add(t)
    return areas


def alt_gg():
    """다른 계정의 교과 평어(gg3_bank.json: {계정: [평가요소…]}) → {계정: 교과발달 영역}. 그 계정으로 들어가면 BANK의 교과발달을 바꾼다."""
    p = HERE / "gg3_bank.json"
    if not p.exists():
        return {}
    out = {}
    for acct, units in json.loads(p.read_text(encoding="utf-8")).items():
        if acct.startswith("_"):
            continue
        cnt, metas, cats = {}, [], []
        for u in units:
            k = (u["sem"], u["subj"])
            cnt[k] = cnt.get(k, 0) + 1
            i = cnt[k]
            cat = f"{u['sem']}학기 {u['subj']} {i}. {u['name']}"
            metas.append({"id": f"{u['sem']}-{u['subj']}-{i}", "sem": u["sem"], "subj": u["subj"], "idx": i,
                          "area": u["area"], "name": u["name"], "cat": cat})
            cats.append({"cat": cat, "items": [clean(t) for t in u["items"]]})
        # 과목별 기본 평어 개수: 평가요소 수(최대 3)
        defn = {}
        for (sem, subj), n in cnt.items():
            defn[subj] = max(defn.get(subj, 0), min(3, n))
        out[acct] = {"id": "gg", "name": "교과발달", "limit": 1500, "target": 3, "cats": cats, "units": metas, "defn": defn}
    return out


def backup(sheets, year):
    """그 해 학생 명단과 7항목 배치(행발기준 A~G열) + 행발최종 K열부터의 추가 문장."""
    base, final = sheets["행발기준"], sheets["행발최종"]
    students = []
    for r in sorted(base):
        row = base[r]
        if r > 1 and row.get("J") and row.get("K", "").isdigit():
            students.append({"no": int(row["K"]), "name": row["J"]})
    slots = {s["no"]: [None] * 7 for s in students}
    for r in sorted(base):
        row = base[r]
        t = row.get("H")
        if not t or not is_sentence(t):
            continue
        for k, col in enumerate("ABCDEFG"):
            v = row.get(col, "")
            if v.isdigit() and int(v) in slots:
                slots[int(v)][k] = clean(t)
    rec = {}
    for s in students:
        items = [t for t in slots[s["no"]] if t]
        for r, row in final.items():
            if row.get("B") == str(s["no"]):
                cols = sorted((c for c in row if len(c) == 1 and "K" <= c <= "Z"), key=lambda c: c)
                items += [clean(row[c]) for c in cols if is_sentence(row[c])]
        rec[str(s["no"])] = items
    target = 6
    for row in base.values():
        if row.get("U") == "요구개수" and row.get("V", "").isdigit():
            target = int(row["V"])
    return {"app": "haengbal", "version": 1, "years": {str(year): {
        "students": students, "recs": {"hb": rec}, "targets": {"hb": target}}}}


def main():
    args = sys.argv[1:]
    if not args:
        sys.exit(__doc__)
    sheets = read_book(args[0])
    if "--backup" in args:
        year = args[args.index("--year") + 1] if "--year" in args else "2024"
        out = Path(args[args.index("--backup") + 1])
        out.write_text(json.dumps(backup(sheets, year), ensure_ascii=False, indent=1), encoding="utf-8")
        print("백업 파일:", out)
        return
    pool = read_book(args[args.index("--pool") + 1]) if "--pool" in args else None
    areas = build(sheets, pool)
    html_path = HERE / "index.html"
    html = html_path.read_text(encoding="utf-8")
    a, b = html.index(START), html.index(END)
    blob = json.dumps(areas, ensure_ascii=False, separators=(",", ":"))
    alt = json.dumps(alt_gg(), ensure_ascii=False, separators=(",", ":"))
    fm = json.dumps(FIXMAP, ensure_ascii=False, separators=(",", ":"))
    html_path.write_text(html[: a + len(START)] + "\nconst BANK=" + blob + ";\nconst FIXMAP=" + fm + ";\nconst GG_ALT=" + alt
                         + ";\n" + html[b:], encoding="utf-8")
    print("고친 문장", len(FIXMAP), "개")
    for ar in areas:
        print(ar["name"], len(ar["cats"]), "묶음", sum(len(c["items"]) for c in ar["cats"]), "문장")


if __name__ == "__main__":
    main()
