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
    return len(t) >= 20 or t.endswith((".", ",", "함", "음", "임", "됨"))


def clean(t):
    return re.sub(r"\s+", " ", t.lstrip("‣").strip())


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
            cur = {"cat": t, "items": []}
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
                    cur["name"][c] = clean(row[c])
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
        if topic and not is_sentence(topic):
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
        {"id": "jr", "name": "진로활동", "limit": 1500, "target": 3, "cats": column_bank(sheets["진로"], "C", header_col="B")},
        {"id": "gg", "name": "교과발달", "limit": 1500, "target": 3, "cats": subject_bank(sheets["교과발달"])},
    ]
    if pool:
        ja, dg, jr, gg, units = pool_areas(pool)
        by = {a["id"]: a for a in areas}
        by["ja"]["cats"], by["dg"]["cats"], by["jr"]["cats"], by["gg"]["cats"] = ja, dg, jr, gg
        by["gg"]["units"] = units  # 교과 평가요소(학기·과목·순서) — 평가 입력과 자동 배치가 쓴다
    return areas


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
    html_path.write_text(html[: a + len(START)] + "\nconst BANK=" + blob + ";\n" + html[b:], encoding="utf-8")
    for ar in areas:
        print(ar["name"], len(ar["cats"]), "묶음", sum(len(c["items"]) for c in ar["cats"]), "문장")


if __name__ == "__main__":
    main()
