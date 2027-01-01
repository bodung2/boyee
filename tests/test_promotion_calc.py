"""승진점수 계산기: 2026.2.28.자 요령의 평정점·상한점·중복 규정을 손으로 계산한 값과 맞춰 본다."""
import json
import pathlib
import shutil
import subprocess

import pytest

ENGINE = pathlib.Path(__file__).parent.parent / "promotion_calc" / "src" / "engine.js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node 없음")

JS = """
const E=require(process.argv[1]),c=JSON.parse(require('fs').readFileSync(0,'utf8'));
const d=s=>s==null?null:E.D(...s.split('-').map(Number));
const i={base:{gubun:'교감 자격연수',kind:'초등',first:d('2000-01-01'),history:true,license:100,demo:[],...c.base},
 periods:(c.periods||[]).map(([kind,s,e])=>({kind,s:d(s),e:d(e)})),years:c.years||{},
 courses:(c.courses||[]).map(([a,hours,score])=>({day:d(a),hours,score})),contests:c.contests||[],
 degrees:(c.degrees||[]).map(([type,related,a])=>({type,related,day:d(a)}))};
if(typeof i.base.first==='string')i.base.first=d(i.base.first);
const r=E.evaluate(i,c.year||2027),item={},area={};
for(const a of r.areas){area[a.area]=a.got;for(const x of a.items)item[x.id]=x.got}
process.stdout.write(JSON.stringify({...r,item,area,row:Object.fromEntries(r.rows.map(x=>[x.name,x.got]))}));
"""


def run(**case):
    p = subprocess.run(["node", "-e", JS, str(ENGINE)], input=json.dumps(case).encode(), capture_output=True)
    assert p.returncode == 0, p.stderr.decode()
    return json.loads(p.stdout)


def near(a, b):
    assert a == pytest.approx(b, abs=1e-6)


def test_career_full_and_partial():
    near(run(periods=[["교사 근무(정규)", "2007-03-01", None]])["career"], 70)
    near(run(periods=[["교사 근무(정규)", "2017-03-01", None]])["career"], 42.66)  # 120개월×0.3555
    # 기본 180개월(가) 64 + 초과 24개월(가) 2.4
    near(run(periods=[["교사 근무(정규)", "2010-03-01", None]])["career"], 66.4)
    # 기간제 2년은 가장 앞이라 초과경력 나: 24×0.0833
    near(run(periods=[["교사 근무(정규)", "2012-03-01", None], ["기간제·강사 근무", "2010-03-01", "2012-02-29"]])["career"], 65.999)


def test_leave():
    base = ["교사 근무(정규)", "2017-03-01", None]
    near(run(periods=[base, ["휴직·정직·직위해제: 경력 불인정", "2020-03-01", "2021-02-28"]])["career"], 38.394)
    near(run(periods=[base, ["휴직: 경력 50% 인정(유학·연수)", "2020-03-01", "2021-02-28"]])["career"], 40.527)
    r = run(periods=[base, ["휴직: 경력 전부 인정(육아·병역·공상 등)", "2020-03-01", "2021-02-28"], ["농어촌 면지역", "2020-03-01", "2022-02-28"]])
    near(r["career"], 42.66)
    near(r["item"]["면"], 0.216)


def test_head_teacher_splits_into_excess():
    # 기본 2.00점 = 6년 2개월 3일, 이후는 초과 부장
    r = run(periods=[["부장(보직교사)", "2017-03-01", None]])
    near(r["item"]["부장"], 2)
    assert 0.95 < r["item"]["초과부장"] < 0.97  # 약 45개월 29일
    # 2020.3.1. 이전의 초과분은 인정하지 않는다
    assert "초과부장" not in run(periods=[["부장(보직교사)", "2010-03-01", "2020-02-29"]])["item"]
    # 2급 시절 부장 제외
    near(run(base={"first": "2018-03-01"}, periods=[["부장(보직교사)", "2017-03-01", "2019-02-28"]])["item"]["부장"], 0.324)


def test_homeroom_overlap():
    # 기본 부장과 담임은 함께, 초과 부장과 담임은 하나만(유리한 초과 부장)
    r = run(periods=[["부장(보직교사)", "2020-03-01", "2022-02-28"], ["담임", "2020-03-01", "2022-02-28"]])
    near(r["item"]["부장"], 0.648)
    near(r["item"]["담임"], 0.216)
    r = run(periods=[["부장(보직교사)", "2014-01-01", "2024-02-29"], ["담임", "2022-03-01", "2024-02-29"]])
    near(r["item"].get("담임", 0), 0)
    assert r["item"]["초과부장"] > 0.9
    assert "담임" not in run(base={"kind": "유치원"}, periods=[["담임", "2020-03-01", "2022-02-28"]])["item"]


def test_ended_items_fade_in_2028():
    p = [["돌봄교실·교과특성화·자율체육·종일반", "2018-03-01", None]]  # 2022.2.28.까지만 48개월
    near(run(periods=p, year=2027)["item"]["돌봄"], 0.576)
    near(run(periods=p, year=2028)["item"]["돌봄"], 0.576)  # 2028.2.29. 평정까지 80%
    near(run(periods=p, year=2029)["item"]["돌봄"], 0.432)
    near(run(periods=[["돌봄교실·교과특성화·자율체육·종일반", "2008-03-01", None]], year=2029)["item"]["돌봄"], 0.96)


def test_caps():
    r = run(periods=[["도서벽지 가지역", "2012-03-01", "2015-02-28"], ["농어촌 면지역", "2015-03-01", None]])
    near(r["area"]["지역"], 2)
    near(run(periods=[["연구학교: 장관 지정", "2010-03-01", "2014-02-28"], ["연구·선도·중심학교: 교육감 지정", "2014-03-01", "2018-02-28"]])["area"]["연구학교"], 1)
    near(run(periods=[["담임", "2020-03-01", None]], year=2040)["item"]["담임"], 1.62)


def test_merit_best_three_of_five():
    y = {"2026": {"merit": 90}, "2025": {"merit": 100}, "2024": {"merit": 80}, "2023": {"merit": 98}, "2022": {"rank": 1, "n": 7}, "2021": {"merit": 100}}
    r = run(years=y)
    assert [c["y"] for c in r["chosen"]] == [2025, 2023, 2022]
    near(r["merit"], 99.34)  # 34+32.34+33
    near(run(years={"2026": {"rank": 2, "n": 54}})["merit"], 33.895)  # 조견표 99.69×0.34


def test_training():
    c = [["2018-01-10", 60, 96], ["2019-01-10", 60, 90], ["2020-01-10", 60, None], ["2016-12-01", 90, 100], ["2022-01-01", 30, 100]]
    near(run(courses=c, base={"license": 89})["training"], 9 - 11 * 0.025 + 18)
    near(run(courses=c, base={"license": 89, "gubun": "교감 승진"})["training"], 9 - 11 * 0.05 + 18)
    # 2029년 평정에는 2019.3.1. 전 연수가 빠진다: 이수 1건뿐이고 성적이 없으면 6점
    near(run(courses=c, base={"license": 100}, year=2029)["training"], 9 + 6)
    # 2016~2025학년도 경과조치(10년 2개월)
    near(run(courses=[["2016-01-15", 60, 96]], base={"license": 100}, year=2026)["training"], 15)
    near(run(courses=[["2016-01-15", 60, 96]], base={"license": 100}, year=2027)["training"], 9)


def test_research():
    c = [{"year": 2018, "scope": "전국", "grade": 3, "people": 4}, {"year": 2019, "scope": "시도", "grade": 3, "people": 2}, {"year": 2019, "scope": "시도", "grade": 3, "people": 3}]
    near(run(contests=c, degrees=[["석사", True, "2015-02-20"]])["row"]["연구실적(대회·학위)"], 2.15)
    near(run(contests=c, degrees=[["박사", True, "2015-02-20"]])["row"]["연구실적(대회·학위)"], 3)


def test_credit_and_violence():
    y = {str(k): {"credit": 9, "violence": True} for k in range(2010, 2027)}
    r = run(years=y)["row"]
    near(r["직무연수 학점"], 1)
    near(r["학교폭력 기여"], 1)
    near(run(years={"2012": {"violence": True}, "2026": {"violence": True, "credit": 3}, "2027": {"credit": 4}})["bonus"], 0.16)


def test_matches_original_workbook_2026():
    """원본 계산표 '25' 시트(2026.2.28.자)의 가산점 합계 1.9656과 같은 값."""
    r = run(year=2026, periods=[["부장(보직교사)", "2023-03-01", "2025-02-28"], ["공단지역(2009.3.1.이후)", "2020-03-01", "2025-02-28"],
                               ["청소년단체 지도", "2018-03-01", "2019-02-28"], ["담임", "2020-03-01", "2025-02-28"]])
    near(sum(r["area"].values()), 1.9656)


def test_dist_is_built_from_source():
    """소스만 고치고 build.py를 잊으면 배포본이 옛 계산식으로 남는다."""
    html = (ENGINE.parent.parent / "dist" / "index.html").read_text(encoding="utf-8")
    for f in ("engine.js", "reader.js"):
        assert (ENGINE.parent / f).read_text(encoding="utf-8") in html
    assert "connect-src 'none'" in html
