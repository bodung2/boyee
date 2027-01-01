"""입력 양식(xlsx)을 만들고, 화면·엔진·양식을 HTML 파일 하나(dist/index.html)로 묶는다.
사용: python promotion_calc/build.py   (openpyxl, node 필요)"""
import base64, datetime as dt, json, pathlib, subprocess
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.properties import PageSetupProperties

HERE = pathlib.Path(__file__).parent
SRC, DIST = HERE / "src", HERE / "dist"
TEMPLATE = "승진점수_입력양식.xlsx"
INK, FILL, HEAD = "1F2A44", "FFF8DC", "17365D"
LINE = Border(*[Side(style="thin", color="C9CED8")] * 4)
FONT = "맑은 고딕"


def kinds():
    out = subprocess.run(["node", "-e", "process.stdout.write(JSON.stringify(Object.keys(require('./engine.js').KINDS)))"],
                         cwd=SRC, capture_output=True, check=True)
    return json.loads(out.stdout.decode("utf-8"))


def sheet(wb, name, title, lines, widths):
    ws = wb.create_sheet(name)
    ws.sheet_view.showGridLines = False
    ws["A1"] = title
    ws["A1"].font = Font(name=FONT, size=15, bold=True, color=INK)
    for i, t in enumerate(lines, 2):
        ws.cell(i, 1, t).font = Font(name=FONT, size=10, color="444B5A")
    for c, w in zip("ABCDEFGHIJ", widths):
        ws.column_dimensions[c].width = w
    return ws


def head(ws, row, col, names):
    for i, n in enumerate(names):
        c = ws.cell(row, col + i, n)
        c.font, c.fill, c.border = Font(name=FONT, bold=True, color="FFFFFF"), PatternFill("solid", fgColor=HEAD), LINE
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[row].height = 24


def cells(ws, r1, r2, cols, fmt=None):
    for r in range(r1, r2 + 1):
        for c in cols:
            x = ws.cell(r, c)
            x.fill, x.border, x.font = PatternFill("solid", fgColor=FILL), LINE, Font(name=FONT, size=11)
            x.alignment = Alignment(horizontal="center", vertical="center")
            if fmt:
                x.number_format = fmt


def dv(ws, ref, kind, a, b=None, msg=""):
    v = DataValidation(type=kind, formula1=a, formula2=b, allow_blank=True, operator=None if kind == "list" else "between")
    v.errorTitle, v.error, v.showErrorMessage = "입력 확인", msg or "목록에서 골라 주세요.", True
    ws.add_data_validation(v)
    v.add(ref)


def date_dv(ws, ref):
    dv(ws, ref, "date", "DATE(1960,1,1)", "DATE(2060,12,31)", "2020-03-01처럼 날짜로 적어 주세요.")


BASIC = [  # 항목, 기본값, 설명, 검사
    ("평정 구분", "교감 자격연수", "교감 자격연수: 1급 정교사 자격으로 / 교감 승진: 이미 교감 자격증이 있는 교사", ("list", '"교감 자격연수,교감 승진"')),
    ("교사 구분", "초등", "담임 가산점 적용 여부와 특수교사 중복 규정이 달라집니다.", ("list", '"초등,특수,유치원"')),
    ("평정 연도(2월 말)", 2027, "2027 = 2027년 2월 말일 기준(2026학년도까지의 실적)", ("whole", "2026", "2045")),
    ("1급 정교사 자격 취득일", None, "2급일 때 맡은 부장 경력은 빠집니다. 예: 2012-08-17", ("date",)),
    ("한국사 요건 충족", None, "한국사능력검정 3급 이상 또는 임용 후 한국사 연수 60시간 이상", ("list", '"예,아니오"')),
    ("자격연수 성적", None, "1급 정교사 자격연수 성적(교감 승진은 교감 자격연수 성적), 100점 만점", ("decimal", "0", "100")),
    ("앞으로 받을 근평 예상 점수", None, "선택. 아직 나오지 않은 학년도를 이 점수로 가정합니다. 예: 95", ("decimal", "0", "100")),
    ("목표 점수", None, "선택. 근평을 포함한 총점 기준으로 부족한 점수를 보여 줍니다.", ("decimal", "0", "210.5")),
    ("수업실기대회 1등급 횟수", None, "교육감 표창 횟수(1회 0.20점)", ("whole", "0", "20")),
    ("수업실기대회 2등급 횟수", None, "1회 0.17점", ("whole", "0", "20")),
    ("수업실기대회 3등급 횟수", None, "1회 0.13점", ("whole", "0", "20")),
    ("수업실기대회 2002~2004년 횟수", None, "1회 0.12점", ("whole", "0", "20")),
    ("1997년까지 부장 점수(종전)", None, "1997.12.31. 이전 경력만. 평정표에 적힌 점수(최대 1.43)", ("decimal", "0", "1.43")),
    ("1997년까지 도서벽지 점수(종전)", None, "1997.12.31. 이전 경력만. 평정표에 적힌 점수(최대 2.00)", ("decimal", "0", "2")),
    ("1997년까지 농어촌 점수(종전)", None, "1997.12.31. 이전 경력만. 평정표에 적힌 점수", ("decimal", "0", "10")),
]


def template(path):
    wb = Workbook()
    ws = wb.active
    ws.title = "안내"
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 100
    guide = [
        ("경기도 교감 승진점수 입력 양식", "t"),
        ("1. 노란 칸에만 적습니다. 모르는 칸은 비워 두어도 됩니다.", ""),
        ("2. 이름, 학교명, 생년월일, 주민등록번호는 적지 않습니다. 계산에 필요하지 않습니다.", "b"),
        ("3. 저장한 뒤 계산 화면에 올리면 결과가 나옵니다. 파일은 내 컴퓨터 안에서만 읽히고 어디로도 전송되지 않습니다.", ""),
        ("", ""),
        ("시트별로 적을 내용", "h"),
        ("1_기본: 평정 구분, 자격 취득일, 자격연수 성적", ""),
        ("2_경력: 언제부터 언제까지 무엇을 했는지 기간으로 적습니다. 지금도 하고 있으면 종료일을 비웁니다.", ""),
        ("3_연도별: 학년도마다 직무연수 학점, 학교폭력 가산점, 근평", ""),
        ("4_직무연수: 60시간 이상 직무연수(성적용 1건 + 이수용 2건)", ""),
        ("5_연구실적: 연구대회 입상, 석·박사 학위", ""),
        ("", ""),
        ("2_경력을 적는 요령", "h"),
        ("교사 근무는 첫 임용일부터 한 줄이면 됩니다. 휴직은 그 기간을 따로 한 줄 더 적으면 알아서 빠집니다.", ""),
        ("같은 해에 담임과 부장을 함께 했으면 두 줄로 적습니다. 함께 인정되지 않는 조합은 프로그램이 유리한 쪽으로 고릅니다.", ""),
        ("부장은 기본과 초과를 나누지 않습니다. 2.00점을 채운 날부터 자동으로 초과 부장으로 계산합니다.", ""),
        ("공단 2009.2.28. 이전 경력: 공단 2km 이내는 '농어촌 면지역', 3km 이내는 '농어촌 읍지역'으로 적습니다.", ""),
        ("앞으로의 계획을 미래 날짜로 적어 두면 몇 년 뒤 점수도 볼 수 있습니다.", ""),
        ("", ""),
        ("기준: 경기도교육청 2026.2.28.자 평정업무 처리요령(유치원, 초등, 특수, 보건). 결과는 참고용이며 최종 점수는 교육청 평정으로 확정됩니다.", ""),
    ]
    for i, (t, k) in enumerate(guide, 1):
        ws.cell(i, 1, t).font = Font(name=FONT, size={"t": 17, "h": 13}.get(k, 11), bold=bool(k), color="B3261E" if k == "b" else INK)
        ws.cell(i, 1).alignment = Alignment(wrap_text=True, vertical="center")
        ws.row_dimensions[i].height = {"t": 32, "h": 24}.get(k, 34 if len(t) > 62 else 20)

    ws = sheet(wb, "1_기본", "기본 정보", ["노란 칸에 적습니다."], [34, 20, 76])
    head(ws, 4, 1, ["항목", "입력", "설명"])
    for i, (k, v, d, chk) in enumerate(BASIC, 5):
        ws.cell(i, 1, k).font = Font(name=FONT, bold=True, color=INK)
        ws.cell(i, 3, d).font = Font(name=FONT, size=10, color="444B5A")
        ws.cell(i, 1).border = ws.cell(i, 3).border = LINE
        cells(ws, i, i, [2], "yyyy-mm-dd" if chk[0] == "date" else None)
        ws.cell(i, 2).value = v
        date_dv(ws, f"B{i}") if chk[0] == "date" else dv(ws, f"B{i}", *chk, msg="설명에 맞는 값을 적어 주세요.")
    ws.freeze_panes = "A5"

    names = kinds()
    lst = wb.create_sheet("목록")
    for i, k in enumerate(names, 1):
        lst.cell(i, 1, k)
    lst.sheet_state = "hidden"

    ws = sheet(wb, "2_경력", "경력과 가산점 기간", ["항목을 목록에서 고르고 시작일과 종료일을 적습니다. 종료일을 비우면 계속하는 것으로 봅니다.",
               "메모 칸은 계산에 쓰지 않습니다. 이름이나 학교명은 적지 마세요."], [42, 16, 16, 40])
    head(ws, 5, 1, ["항목", "시작일", "종료일", "메모(선택)"])
    cells(ws, 6, 205, [1, 4])
    cells(ws, 6, 205, [2, 3], "yyyy-mm-dd")
    dv(ws, "A6:A205", "list", f"목록!$A$1:$A${len(names)}")
    date_dv(ws, "B6:C205")
    ws["C5"].comment = Comment("지금도 하고 있으면 비워 두세요.", "안내")
    ws.freeze_panes = "A6"

    ws = sheet(wb, "3_연도별", "학년도별 학점·학교폭력·근평", ["2026학년도 = 2026.3.1. ~ 2027.2.28. (2015년 이전 학점은 그해 1~12월, 2016학년도는 2016.1.1.~2017.2.28.)",
               "학점은 직무연수성적이나 자격연수에 쓴 연수를 뺀 값입니다. 한 해 4학점까지 인정됩니다.",
               "근평은 점수를 알면 점수만, 모르면 학교 안 순위와 평정 인원(3~110명)을 적습니다. 징계·경고 감점은 순위로 알 수 없으니 점수로 적습니다."],
               [12, 16, 18, 14, 14, 14])
    head(ws, 6, 1, ["학년도", "직무연수 학점", "학교폭력 가산점", "근평 점수", "근평 순위", "근평 인원"])
    for i, y in enumerate(range(2036, 1994, -1), 7):
        ws.cell(i, 1, y).font = Font(name=FONT, bold=True, color=INK)
        ws.cell(i, 1).alignment, ws.cell(i, 1).border = Alignment(horizontal="center"), LINE
    last = 7 + len(range(2036, 1994, -1)) - 1
    cells(ws, 7, last, [2, 3, 4, 5, 6])
    dv(ws, f"B7:B{last}", "decimal", "0", "100", "학점 숫자를 적어 주세요.")
    dv(ws, f"C7:C{last}", "list", '"예,아니오"')
    dv(ws, f"D7:D{last}", "decimal", "0", "100", "0~100 사이 점수를 적어 주세요.")
    dv(ws, f"E7:F{last}", "whole", "1", "110", "1~110 사이 숫자를 적어 주세요.")
    ws.freeze_panes = "B7"

    ws = sheet(wb, "4_직무연수", "60시간 이상 직무연수", ["성적이 좋은 1건(95점 초과면 6점)과 이수 2건(12점)이 필요합니다. 평정일 기준 10년이 지나면 빠집니다.",
               "3년 안에 들은 비슷한 연수는 하나만 인정됩니다. 여기에 적은 연수는 3_연도별 학점에서 빼야 합니다."], [18, 12, 14, 44])
    head(ws, 5, 1, ["이수일", "시간", "성적", "메모(선택)"])
    cells(ws, 6, 35, [1], "yyyy-mm-dd")
    cells(ws, 6, 35, [2, 3, 4])
    date_dv(ws, "A6:A35")
    dv(ws, "B6:B35", "decimal", "1", "2000", "이수 시간을 숫자로 적어 주세요.")
    dv(ws, "C6:C35", "decimal", "0", "100", "0~100 사이 점수를 적어 주세요.")
    ws.freeze_panes = "A6"

    ws = sheet(wb, "5_연구실적", "연구대회 입상과 학위", ["교사로 임용된 뒤의 실적만 적습니다. 한 학년도에 여러 번 입상했으면 가장 높은 1건만 반영됩니다.",
               "자격연수 성적으로 쓴 학위와 학점으로 쓴 학위는 적지 않습니다."], [14, 14, 12, 14, 4, 12, 14, 16])
    head(ws, 5, 1, ["입상 학년도", "대회 규모", "등급", "공동 인원"])
    head(ws, 5, 6, ["학위", "직무 관련", "취득일"])
    cells(ws, 6, 35, [1, 2, 3, 4])
    cells(ws, 6, 11, [6, 7])
    cells(ws, 6, 11, [8], "yyyy-mm-dd")
    dv(ws, "A6:A35", "whole", "1970", "2050", "2024처럼 학년도를 적어 주세요.")
    for ref, l in [("B6:B35", "전국,시도"), ("C6:C35", "1등급,2등급,3등급"), ("D6:D35", "1인,2인,3인,4인 이상"), ("F6:F11", "석사,박사"), ("G6:G11", "예,아니오")]:
        dv(ws, ref, "list", f'"{l}"')
    date_dv(ws, "H6:H11")
    ws.freeze_panes = "A6"

    wb.move_sheet("목록", offset=len(wb.sheetnames))
    for s in wb:
        s.page_setup.orientation, s.page_setup.fitToWidth, s.page_setup.fitToHeight = "landscape", 1, 0
        s.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    wb.properties.creator = wb.properties.lastModifiedBy = "승진점수 계산기"
    wb.properties.created = wb.properties.modified = dt.datetime(2026, 2, 28)
    wb.save(path)


def main():
    DIST.mkdir(exist_ok=True)
    template(DIST / TEMPLATE)
    html = (SRC / "app.html").read_text(encoding="utf-8")
    for tag, text in [("@@ENGINE@@", (SRC / "engine.js").read_text(encoding="utf-8")), ("@@READER@@", (SRC / "reader.js").read_text(encoding="utf-8")),
                      ("@@TEMPLATE@@", base64.b64encode((DIST / TEMPLATE).read_bytes()).decode())]:
        assert html.count(tag) == 1, tag
        html = html.replace(tag, text)
    (DIST / "index.html").write_text(html, encoding="utf-8", newline="\n")
    print("완료:", DIST / "index.html", f"{len(html) // 1024}KB")


if __name__ == "__main__":
    main()
