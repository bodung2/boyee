"""이더리움 원본 토큰 전송(AWS 공개 자료)에서 만든 온체인 신호 두 개(docs/STRATEGY_FINDINGS.md 5-24). 봇은 fetch()를 쓴다(chainflow.py).

    pip install pyarrow
    python -m perp_bot.lab.eth_flow get 2021-01-01 2026-12-31    # 하루 약 74MB(필요한 열만), 이미 받은 날은 건너뜀
    python -m perp_bot.lab.eth_flow build                        # 하루 요약 모으기
    python -m perp_bot.lab.eth_flow test                         # 달러 유입·쓰임 신호 성적

- 달러 유입: 거래소로 순유입된 USDT·USDC 7일 + USDC 순발행 7일, 각각 지난 1년 안 순위의 평균(0~1).
- 쓰임: 체인 코인은 탈중앙 거래대금 7일/30일 증가, 이더리움 토큰은 활성 주소 7일/30일 증가. 날마다 코인 사이 순위의 평균.
전날 자료는 UTC 04시쯤 올라온다. 거래소 지갑 주소는 널리 알려진 것만 쓰므로 모든 입출금을 잡지는 못한다.
"""
import io
import json
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import pandas as pd
import requests

from . import onchain as O

BASE = "https://aws-public-blockchain.s3.us-east-2.amazonaws.com/"
RAW = O.D / "eth"
CEX = {
    "Binance": """
        0x564286362092d8e7936f0549571a803b203aaced
        0x0681d8db095565fe8a346fa0277bffde9c0edbbf
        0xd551234ae421e3bcba99a0da6d736074f22192ff
        0x85b931a32a0725be14285b66f1a22178c672d69b
        0x708396f17127c42383e3b9014072679b2f60b82f
        0x4e9ce36e442e55ecd9025b9a6e0d88485d628a67
        0xbe0eb53f46cd790cd13851d5eff43d12404d33e8
        0x28c6c06298d514db089934071355e5743bf21d60
        0x21a31ee1afc51d94c2efccaa2092ad1028285549
        0xdfd5293d8e347dfe59e90efd55b2956a1343963d
        0x56eddb7aa87536c09ccc2793473599fd21a8b17f
        0x9696f59e4d72e237be84ffd425dcad154bf96976
        0x4976a4a02f38326660d17bf34b431dc6e2eb2327
        0xf977814e90da44bfa03b6295a0616a897441acec
        0x3f5ce5fbfe3e9af3971dd833d26ba9b5c936f0be
    """,
    "Coinbase": """
        0x3cd751e6b0078be393132286c442345e5dc49699
        0xb5d85cbf7cb3ee0d56b3bb207d5fc4b82f43f511
        0xeb2629a2734e272bcc07bda959863f316f4bd4cf
        0x71660c4005ba85c37ccec55d0c4493e66fe775d3
        0x503828976d22510aad0201ac7ec88293211d23da
        0xddfabcdc4d8ffc6d5beaf154f18b778f892a0740
        0xa9d1e08c7793af67e9d92fe308d5697fb81d3e43
    """,
    "OKX": """
        0x6cc5f688a315f3dc28a7781717a9a798a59fda7b
        0x98ec059dc3adfbdd63429454aeb0c990fba4a128
    """,
    "Kraken": """
        0x2910543af39aba0cd09dbb2d50200b3e800a63d2
        0x267be1c1d684f78cb4f6a176c4911b741e4ffdc0
    """,
    "Bybit": "0xf89d7b9c864f589bbf53a82105107622b35eaa40",
    "Gate": "0x0d0707963952f2fba59dd06f2b425ace40b492fe",
    "Kucoin": "0xd6216fc19db775df9774a6e33526131da7d19a2c",
    "Upbit": "0xba826fec90cefdf6706858e5fbafcb27a290fbe0",
    "Bithumb": "0x88d34944cf554e9cccf4a24292d891f620e9c94f",
    "HTX": """
        0xe93381fb4c4f14bda253907b18fad305d799241a
        0x46340b20830761efd32832a74d7169b29feb9758
    """,
    "MEXC": "0x75e89d5979e4f6fba9f97c104c2f0afb3f1dcb88",
    "Bitfinex": "0x77134cbc06cb00b66f4c7e623d5fdbf6777635ec",
    "Crypto.com": "0x6262998ced04146fa42253a5c0af90ca02dfd2a3",
}
WALLET = {a: k for k, v in CEX.items() for a in v.split()}
TOKEN = {
    "1000SHIB": "0x95ad61b0a150d79219dcf64e1e6cc01f0b64c4ce",
    "1000PEPE": "0x6982508145454ce325ddbe47a25d4ec3d2311933",
    "MANA": "0x0f5d2fb29fb7d3cfee444a200298f468908cc942",
    "GRT": "0xc944e90c64b2c07662a292be6244bdf05cda44a7",
    "AXS": "0xbb0e17ef65f82ab018d8edd776e8dd940327b28b",
    "CHZ": "0x3506424f91fd33084466f402d5d97f05f8e3b4af",
    "FET": "0xaea46a60368a7bd060eec7df8cba43b7ef41ad85",
    "MKR": "0x9f8f72aa9304c8b593d555f12ef6589cc3a579a2",
    "WLD": "0x163f8c2467924be0ae7b5347228cabf260318753",
    "BAT": "0x0d8775f648430679a709e98d2b0cb6250d2887ef",
    "MATIC": "0x7d1afa7b718fb893db30a3abc0cfc608aacfebb0",
    "LINK": "0x514910771af9ca656af840dff83e8264ecf986ca",
    "UNI": "0x1f9840a85d5af5bf1d1762f925bdaddc4201f984",
    "ARB": "0xb50721bcf8d664c30412cfbc6cf7a15145234ad1",
    "USDT": "0xdac17f958d2ee523a2206206994597c13d831ec7",
    "USDC": "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
}
ZERO = "0x" + "0" * 40
# 기호만 같은 다른 토큰(MET=Metronome, TON=Tokamak, MON=MON Protocol, XAI=SideShift, TST=The Standard, ZEN=Zenland, BTC=펀드 토큰)
WRONG = ("MET", "TON", "MON", "XAI", "TST", "ZEN", "BTC", "MOVE")


def tokens():
    """토큰 주소 → 바이낸스 선물 기호(DefiLlama 목록 + 위 표)."""
    c, a = set(pd.read_pickle(O.D / "px.pkl")[0].columns), dict(TOKEN)
    for p in json.load(open(O.D / "ll" / "protocols.json")):
        x, s = str(p.get("address") or "").replace("ethereum:", "").lower(), str(p.get("symbol")).upper()
        s = "1000" + s if "1000" + s in c else s
        if x.startswith("0x") and len(x) == 42 and s in c:
            a.setdefault(s, x)
    return {v: k for k, v in a.items() if k not in WRONG}


class Ranged(io.RawIOBase):
    """필요한 열만 받으려고 HTTP 범위 요청을 파일처럼 쓴다."""
    def __init__(self, url, ses):
        self.url, self.ses, self.pos = url, ses, 0
        self.size = int(ses.head(url, timeout=30).headers["content-length"])

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, o, w=0):
        self.pos = o if w == 0 else self.pos + o if w == 1 else self.size + o
        return self.pos

    def read(self, n=-1):
        n = self.size - self.pos if n < 0 else min(n, self.size - self.pos)
        if n <= 0:
            return b""
        for i in range(5):
            try:
                b = self.ses.get(self.url, headers={"Range": f"bytes={self.pos}-{self.pos + n - 1}"}, timeout=90).content
                if len(b) == n:
                    self.pos += n
                    return b
            except requests.RequestException:
                pass
            time.sleep(2 * (i + 1))
        raise OSError("원본 자료를 받지 못함")


def summarize(x):
    """하루 전송(s, from_address, to_address, value) → 코인별 요약. 거래소끼리 옮긴 것은 입출금으로 세지 않는다."""
    f, o = x.from_address.map(WALLET), x.to_address.map(WALLET)
    g = x.groupby("s")
    n = pd.DataFrame({"tx": g.size(), "snd": g.from_address.nunique(), "rcv": g.to_address.nunique()})
    for k, m in (("in_sum", o.notna() & f.isna()), ("out_sum", f.notna() & o.isna()), ("mint", x.from_address == ZERO), ("burn", x.to_address == ZERO)):
        n[k] = x[m].groupby("s").value.sum()
    return n.fillna(0)


def fetch(d, T):
    """하루치 원본 전송 요약. T: 토큰 주소 → 코인 기호. 줄 묶음마다 걸러서 기억 공간을 적게 쓴다. 자료가 없으면 예외."""
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    ses, R = requests.Session(), []
    r = ses.get(f"{BASE}?list-type=2&prefix=v1.0/eth/token_transfers/date={d}", timeout=30)
    r.raise_for_status()
    for k in re.findall("<Key>([^<]*)", r.text):
        f = pq.ParquetFile(Ranged(BASE + k, ses), pre_buffer=True)
        for i in range(f.num_row_groups):
            t = f.read_row_group(i, columns=["token_address", "from_address", "to_address", "value"])
            R.append(t.filter(pc.is_in(t["token_address"], pa.array(list(T)))).to_pandas())
    if not R:
        raise ValueError("아직 올라오지 않음")
    x = pd.concat(R)
    x["s"], x["value"] = x.token_address.map(T), pd.to_numeric(x.value, errors="coerce")
    for c in ("from_address", "to_address"):            # 앞에 0을 채운 64자리로 온다
        x[c] = "0x" + x[c].str[-40:]
    return summarize(x)


def day(d):
    out = RAW / f"{d}.pkl"
    if out.exists():
        return d, "있음"
    try:
        n = fetch(d, tokens())
        n.to_pickle(out)
        return d, int(n.tx.sum())
    except Exception as e:                                   # 원본이 빈 날(2025-09-30)은 건너뜀
        return d, f"실패: {str(e)[:80]}"


def get(a, b):
    RAW.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(8) as ex:
        for d, r in ex.map(day, [str(x.date()) for x in pd.date_range(a, b)]):
            if r != "있음":
                print(d, r, flush=True)


def build():
    fs = sorted(RAW.glob("*.pkl"))
    x = pd.concat({pd.Timestamp(p.stem, tz="UTC"): pd.read_pickle(p) for p in fs}, names=["d", "s"])
    x.to_pickle(O.D / "eth_flow.pkl")
    print("날", len(fs), "줄", len(x))


def load():
    x = pd.read_pickle(O.D / "eth_flow.pkl")
    d = x.index.get_level_values("d")
    ix = pd.date_range(d.min(), d.max())
    return lambda k: x[k].unstack("s").reindex(ix).astype(float)


def dollar(U, n=7, look=365):
    """달러 유입 순위(0~1). 높을수록 새 달러가 많이 들어온 것."""
    i, o = (U(k)[["USDT", "USDC"]].sum(axis=1) / 1e6 for k in ("in_sum", "out_sum"))
    new, g = (U("mint") - U("burn"))["USDC"] / 1e6, i + o
    roll = lambda s: s.rolling(n, min_periods=max(1, n // 2)).sum()          # noqa: E731
    return (O.pct(roll(i - o) / g.rolling(90, min_periods=45).sum(), look) + O.pct(roll(new) / g.rolling(90, min_periods=45).mean(), look)) / 2


def usage(U, ok, a=7, b=30):
    """코인별 쓰임 증가 순위(0~1)."""
    ad = (U("snd") + U("rcv")).drop(columns=["USDT", "USDC", "ETH", "MATIC", "POL"], errors="ignore").drop(columns=list(WRONG), errors="ignore")
    parts = [O.grow(O.chain_panel()["dex"], a, b), O.grow(ad, a, b).where(ad.rolling(30).mean() > 50)]
    return pd.concat([x.reindex(ok.index).reindex(columns=ok.columns).where(ok).rank(axis=1, pct=True) for x in parts]).groupby(level=0).mean()


def test():
    c, v, f, r, ok = O.setup()
    U = load()
    p = (2 * dollar(U) - 1).shift(O.LAG).reindex(c.index)
    alt = (r - f).where(ok).drop(columns=["BTC", "ETH"]).clip(-.9, 1).mean(axis=1)
    for k, x in (("BTC", r.BTC - f.BTC), ("알트 평균", alt)):
        y = p * x - p.diff().abs() * O.COST
        print(f"달러 유입 → {k}: 샤프 ~2023 {O.sh(y[:'2023']):+.2f}, 2024~ {O.sh(y[O.CUT:]):+.2f}, 전체 t {O.t_(y):+.1f}")
    O.report("쓰임 위 20% 롱·아래 20% 숏", usage(U, ok), r, f, ok)


if __name__ == "__main__":
    a = sys.argv[1:]
    get(a[1], a[2]) if a[0] == "get" else {"build": build, "test": test}[a[0]]()
