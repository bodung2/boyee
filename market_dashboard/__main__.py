"""사용법:
  python -m market_dashboard lab [--upload]    전략 실험실 화면(--upload: 내 드라이브에 올려 웹앱 ?page=lab으로 보기)
  python -m market_dashboard run              시세·거시 데이터 받기 → 백테스트 → output/market/dashboard.html
  python -m market_dashboard run --notify     위 작업 + 오늘의 답을 텔레그램으로(TELEGRAM_BOT_TOKEN·CHAT_ID)
  python -m market_dashboard run --offline    받아 둔 데이터(data/market/)로만 다시 계산
  python -m market_dashboard run --base USD   달러 기준 수익으로 평가(기본 원화)
  python -m market_dashboard run --out site   결과를 site/index.html로(GitHub Pages 배포용)
  python -m market_dashboard analyze          자산군별 경향·'어느 구간에서 사면 좋았나' 표를 출력
  python -m market_dashboard sectors --out site   미국 주식 섹터 지도 → site/sectors.html (--country US KR 로 한국 섹터도)
  python -m market_dashboard krstocks --out site  한국 시가총액 상위 200종목 지도(추세 × 거래대금) → site/kr.html
  python -m market_dashboard brief --out site     세 화면의 오늘 요약 → site/brief.json + 시황 기록(site/history.html)
  python -m market_dashboard chart --out site     시장 차트(지수 일봉·위험 신호 띠·시황 점) → site/chart.json
  python -m market_dashboard krfactors        한국 주식 종목 선정 방식(가치·수익성·저변동·모멘텀·수급 등) 비교
  python -m market_dashboard krcombo          기준 섞기 비교 + 고배당이 왜 잘됐나 분해
  python -m market_dashboard indicators       시황에서 추적할 지표 고르기(지표 상태별 그다음 시장 백테스트)
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from naver_autopost.config import ROOT, _load_dotenv
from naver_autopost.notify import send_text

from . import backtest, data, html, products, report
from .signals import Params

CACHE = ROOT / "data" / "market"
OUT = ROOT / "output" / "market"

KST = timezone(timedelta(hours=9))

log = logging.getLogger("market_dashboard")


def summary(d: dict) -> str:
    picks = [a for a in d["assets"] if a["weight"] > 0]
    cash = 1 - sum(a["weight"] for a in picks)
    lines = [f"[자산군 모멘텀] {d['asof']} 기준"]
    if picks:
        lines.append("규칙상 목표: " + ", ".join(
            f"{a['name']} {a['weight'] * 100:.0f}%{' 🔥분할' if a['overheat'] else ''}" for a in picks)
            + f", 현금 {cash * 100:.0f}%")
    else:
        lines.append("규칙상 목표: 전부 현금(현금보다 강한 추세 없음)")
    turning = [a["name"] for a in d["assets"] if a["quadrant"] == "회복" and (a["x"] or -9) > -0.3]
    if turning:
        lines.append("곧 넘어올 수 있음(회복→주도 경계): " + ", ".join(turning))
    liq = d["liquidity"]["temp"]
    if liq is not None:
        lines.append(f"유동성 온도 {liq:+.2f}")
    lines.append(f"다음 리밸런싱 {d['next_rebalance']} · 참고 자료, 매매 신호 아님")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="market_dashboard")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--offline", action="store_true")
    r.add_argument("--notify", action="store_true")
    r.add_argument("--base", choices=["KRW", "USD"], default="KRW")
    r.add_argument("--out", help="이 폴더에 index.html로 저장(기본: output/market/dashboard.html)")
    r.add_argument("--public", action="store_true", help="공개용: 규칙상 편입·목표 비중·살 상품·전략 백테스트를 빼고 저장")
    an = sub.add_parser("analyze")
    an.add_argument("--offline", action="store_true")
    sub.add_parser("krfactors")
    sub.add_parser("krcombo")
    sub.add_parser("indicators")
    se = sub.add_parser("sectors")
    se.add_argument("--offline", action="store_true")
    se.add_argument("--out", help="이 폴더에 sectors.html로 저장(기본: output/market/)")
    se.add_argument("--check-names", action="store_true", help="티커가 맞는 종목인지 Yahoo 이름과 나란히 출력")
    se.add_argument("--country", nargs="+", default=["US"], choices=["US", "KR"], help="지도에 넣을 나라(기본 미국만)")
    se.add_argument("--public", action="store_true", help="공개용: 규칙상 편입·비중·전략 백테스트를 빼고 저장")
    ch = sub.add_parser("chart")
    ch.add_argument("--out", help="chart.json을 저장할 폴더(기본: output/market/)")
    br = sub.add_parser("brief")
    br.add_argument("--out", help="brief.json·history.html을 저장할 폴더(기본: output/market/)")
    br.add_argument("--src", help="dashboard·sectors·kr.json이 있는 폴더(기본: --out)")
    br.add_argument("--no-archive", action="store_true", help="날짜별 기록·블로그 링크를 건드리지 않음")
    lb = sub.add_parser("lab")
    lb.add_argument("--out", help="lab.html을 저장할 폴더(기본: output/market/)")
    lb.add_argument("--src", help="전략 실험실 결과 파일(기본: data/lab/results.json)")
    lb.add_argument("--upload", action="store_true",
                    help="웹앱(나만 보기)용 화면을 내 구글 드라이브 strategy_lab.html로도 올린다(docs/QUEST_BOARD_WEBAPP.md)")
    ks = sub.add_parser("krstocks")
    ks.add_argument("--offline", action="store_true")
    ks.add_argument("--out", help="이 폴더에 kr.html로 저장(기본: output/market/)")
    ks.add_argument("--public", action="store_true", help="공개용: 고배당 30 전략 소개를 빼고 저장")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _load_dotenv(ROOT / ".env")

    if args.cmd == "lab":
        from . import lab_html

        out = Path(args.out) if args.out else OUT
        out.mkdir(parents=True, exist_ok=True)
        f = lab_html.build(out, Path(args.src) if args.src else lab_html.RESULTS)
        if f is None:
            print("전략 실험실 결과 파일이 아직 없습니다. 먼저 python -m perp_bot lab 을 실행하세요.")
            return 1
        print(f"[전략 실험실] {f}")
        if args.upload:
            try:
                src = Path(args.src) if args.src else lab_html.RESULTS
                lab_html.upload(src)
                from perp_bot.lab import summary as lab_summary
                lab_summary.upload(src)
                print("[전략 실험실] 드라이브에 올렸습니다(strategy_lab.html·lab_summary.json, 나만 보기) → 투자 웹앱 🧪 탭")
            except Exception as e:  # noqa: BLE001  (화면 파일은 이미 만들었으니 올리기 실패만 알린다)
                print(f"[전략 실험실] 드라이브 올리기 실패: {e}")
                return 1
        return 0

    if args.cmd == "indicators":
        from . import indicators, kr_factors

        px, fred = indicators.fetch(CACHE)
        snap = None
        if os.environ.get("KRX_ID") and os.environ.get("KRX_PW"):
            snaps = kr_factors.load(CACHE / "krx")
            print(f"한국거래소 월말 스냅숏 {len(snaps)}개")
            if len(snaps) >= 24:
                snap = indicators.snapshot_signals(snaps)
        print(indicators.report(indicators.run(px, fred, snap)))
        return 0

    if args.cmd == "krcombo":
        from . import kr_combo, kr_factors

        snaps = kr_factors.load(CACHE / "krx")
        if len(snaps) < 24:
            print("데이터가 부족해 중단(한국거래소 접속 실패 가능)")
            return 2
        p = kr_factors.panel(snaps)
        ret, uni, sc = kr_factors.monthly_returns(p), kr_factors.universe(p), kr_factors.scores(p)
        market = ret.where(uni).mean(axis=1).iloc[:-1]
        try:
            import yfinance as yf

            k200 = yf.download("069500.KS", start="2009-12-01", auto_adjust=True, progress=False)["Close"].squeeze()
        except Exception:
            k200 = None
        res = kr_combo.run_combos(p, ret, uni, sc, market, kr_factors.monthly_benchmark(k200, market.index))
        print(kr_combo.report(res, kr_combo.dividend_anatomy(p, ret, uni, sc, market)))
        return 0

    if args.cmd == "krfactors":
        from . import kr_factors

        snaps = kr_factors.load(CACHE / "krx")
        print(f"월말 스냅숏 {len(snaps)}개")
        if len(snaps) < 24:
            print("데이터가 부족해 중단(한국거래소 접속 실패 가능)")
            return 2
        try:
            import yfinance as yf

            k200 = yf.download("069500.KS", start="2009-12-01", auto_adjust=True, progress=False)["Close"].squeeze()
        except Exception:
            k200 = None
        res = kr_factors.run(snaps, k200)
        names = {}
        try:
            from pykrx import stock

            for c in {c for v in res["current"].values() for c in v[:10]}:
                names[c] = stock.get_market_ticker_name(c)
        except Exception as e:
            log.warning("종목명 실패: %s", e)
        print(kr_factors.report(res, names))
        return 0

    if args.cmd == "sectors":
        from . import sector_html, sectors
        from .sector_universe import COUNTRIES

        if args.check_names:
            import yfinance as yf

            for c in COUNTRIES:
                pairs = [(s.etf, s.etf_name) for s in c.sectors] + [(c.benchmark, c.benchmark_name), (c.cash, "현금 기준")]
                if c.key == "KR":
                    pairs += [(t, n) for s in c.sectors for t, n in s.stocks.items()]
                for t, n in dict(pairs).items():
                    try:
                        info = yf.Ticker(t).info or {}
                        yname = info.get("longName") or info.get("shortName") or "?"
                    except Exception as e:
                        yname = f"실패: {e}"
                    print(f"  {t:<12} 우리 이름 {n:<28} Yahoo 이름 {yname}")
            return 0

        got = {}
        for c in [c for c in COUNTRIES if c.key in args.country]:
            try:
                got[c.key] = (pd.read_pickle(CACHE / f"sectors_{c.key}.pkl") if args.offline
                              else sectors.fetch(c, CACHE))
            except Exception as e:
                log.warning("%s 섹터 시세 없음: %s", c.name, e)
        d = sectors.build(got)
        d["generated"] = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
        print(sectors.summary(d))
        if args.public:
            from . import public
            d = public.sectors(d)
        out = Path(args.out) if args.out else OUT
        out.mkdir(parents=True, exist_ok=True)
        (out / "sectors.json").write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        (out / "sectors.html").write_text(sector_html.render(d), encoding="utf-8")
        print(f"섹터 지도: {out / 'sectors.html'}")
        return 0

    if args.cmd == "chart":
        from . import brief, chart

        out = Path(args.out) if args.out else OUT
        out.mkdir(parents=True, exist_ok=True)
        ohlc = chart.fetch_ohlc(CACHE)
        try:
            credit = brief._fred("BAA10Y")
        except Exception as e:  # noqa: BLE001
            log.warning("신용 스프레드 받기 실패(띠는 지수 두 신호로만): %s", e)
            credit = None
        arch = CACHE / "briefs"
        posts_path = arch / "posts.json"
        posts = json.loads(posts_path.read_text(encoding="utf-8")) if posts_path.exists() else {}
        d = chart.build(ohlc, brief.load_archive(arch), posts, chart.risk_history(ohlc["GSPC"]["Close"], credit))
        (out / "chart.json").write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        on_days = sum(1 for r in d["risk"].values() if r["on"])
        print(f"[시장 차트] {d['asof']} · 지수 {len(d['series'])}개 · 위험 신호 띠 {len(d['risk'])}일(켜진 날 {on_days}일)"
              f" · 시황 기록 점 {len(d['marks'])}개")
        return 0

    if args.cmd == "brief":
        from . import brief, history_html

        out = Path(args.out) if args.out else OUT
        src = Path(args.src) if args.src else out
        out.mkdir(parents=True, exist_ok=True)

        def read(name):
            f = src / name
            return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None

        arch = CACHE / "briefs"
        archive = [] if args.no_archive else brief.load_archive(arch)
        for fixed in brief.repair_stale_archive(archive):     # 야후 지연으로 전날 값이 들어간 지난 요약 바로잡기
            brief.save_archive(arch, fixed)
        today = datetime.now(KST).strftime("%Y-%m-%d")
        b = brief.build(read("dashboard.json"), read("sectors.json"), read("kr.json"), brief.fetch_markets(),
                        prev=brief.previous(archive, today), risk=brief.fetch_risk())
        blog_id = (os.environ.get("NAVER_BLOG_ID_MARKET") or os.environ.get("NAVER_BLOG_ID_INVEST") or "").strip()
        if not args.no_archive:
            brief.save_archive(arch, b)
            posts = brief.sync_posts(arch, blog_id)
            if posts:
                d = max(posts)
                b["latest_post"] = {"date": d, **posts[d]}
            rows = brief.history_rows(brief.load_archive(arch), posts)
            (out / "history.html").write_text(
                history_html.render(rows, f"https://blog.naver.com/{blog_id}" if blog_id else ""), encoding="utf-8")
        (out / "brief.json").write_text(json.dumps(b, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[시황 요약] {b['date']}")
        for sg in (b.get("risk") or {}).get("signals", []):
            print(f"  · 위험 신호 {sg['key']}: {sg['state']} ({sg['label']}, 값 {sg['value']})")
        for line in b["headline"]:
            print("  " + line)
        return 0

    if args.cmd == "krstocks":
        from . import kr_html, kr_stocks

        out = Path(args.out) if args.out else OUT
        out.mkdir(parents=True, exist_ok=True)
        try:
            if args.offline:
                uni = pd.read_pickle(CACHE / "kr_universe.pkl")
                close, vol = pd.read_pickle(CACHE / "kr_prices.pkl")
                d = kr_stocks.build(uni, close, vol)
            elif os.environ.get("DATA_GO_KR_KEY", "").strip():
                # 공공데이터포털(금융위원회 주식시세정보, 이용허락 제한 없음) — 공개 배포용 출처
                from . import kr_public

                key = os.environ["DATA_GO_KR_KEY"].strip()
                snap = kr_public.latest(key)
                uni = kr_public.universe(snap)
                panel = kr_public.update_panel(key, list(uni.index), CACHE, snap)
                close, vol = kr_public.prices(panel, list(uni.index), kr_stocks.BENCH)
                d = kr_stocks.build(uni, close, vol, bench_name=kr_public.BENCH_NAME,
                                    bench_short=kr_public.BENCH_SHORT, source=kr_public.SOURCE)
            else:
                uni = kr_stocks.fetch_universe(CACHE)
                close, vol = kr_stocks.fetch_prices(uni, CACHE)
                d = kr_stocks.build(uni, close, vol)
        except Exception as e:
            log.exception("한국 종목 지도 실패")
            (out / "kr.html").write_text(kr_html.render_error(str(e)), encoding="utf-8")
            return 1
        d["generated"] = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
        if args.public:
            from . import public
            d = public.kr(d)
        (out / "kr.json").write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        (out / "kr.html").write_text(kr_html.render(d), encoding="utf-8")
        print(kr_stocks.summary(d))
        print(f"한국 종목 지도: {out / 'kr.html'}")
        return 0

    if args.cmd == "analyze":
        from . import analysis
        from .universe import by_key

        close = (pd.read_csv(CACHE / "prices.csv", index_col=0, parse_dates=True) if args.offline
                 else data.fetch_prices(CACHE))
        usd, krw = data.to_base(close, "USD"), data.to_base(close, "KRW")
        a = analysis.run(usd, krw, Params())
        print(analysis.as_text(a, {k: v.name for k, v in by_key().items()}))
        print()
        print("== 백테스트(원화) 규칙 비교 ==")
        bench_start = max(krw[k].first_valid_index() for mix in report.BENCHMARKS.values() for k in mix)
        for name, vp in report.variants(Params())[:2]:
            r = backtest.run(usd, krw, vp, start=str(bench_start.date()))
            m = backtest.metrics(r["nav"], krw[report.CASH_KEY])
            print(f"  {name:<22} " + " ".join(f"{k} {v * 100:+.1f}%" if k != "샤프" else f"샤프 {v:.2f}" for k, v in m.items())
                  + f" 회전율 {r['turnover_per_year']:.1f}배/년")
        return 0

    if args.offline:
        close = pd.read_csv(CACHE / "prices.csv", index_col=0, parse_dates=True)
        fred_path = CACHE / "fred.csv"
        fred = pd.read_csv(fred_path, index_col=0, parse_dates=True) if fred_path.exists() else pd.DataFrame()
        prod_path = CACHE / "products.json"
        live = json.loads(prod_path.read_text(encoding="utf-8")) if prod_path.exists() else {}
    else:
        close = data.fetch_prices(CACHE)
        fred = data.fetch_fred(CACHE)
        live = products.fetch_live(CACHE)

    d = report.build(close, fred, Params(), base=args.base, products_live=live)
    d["generated"] = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    text = summary(d)          # 텔레그램(나만 보는 알림)은 규칙상 비중까지
    if args.public:
        from . import public
        d = public.assets(d)
    out = Path(args.out) if args.out else OUT
    out.mkdir(parents=True, exist_ok=True)
    (out / "dashboard.json").write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    page = out / ("index.html" if args.out else "dashboard.html")
    page.write_text(html.render(d), encoding="utf-8")
    if os.environ.get("DASHBOARD_URL"):
        text += "\n" + os.environ["DASHBOARD_URL"]
    print(text)
    print(f"대시보드: {page}")
    if args.notify:
        send_text(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip(), text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
