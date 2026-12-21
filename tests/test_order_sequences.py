"""고정 난수 시드 시험: 응답 유실·부분 체결·조회 지연·주문 조회 장애·외부 체결·재시작·중복 명령·목표 변경을 섞는다.
매 호출 전후 불변식을 검사한다(마지막 잔고만 보지 않는다).
- 위험 증가 주문 직전: 계좌에 결과를 모르는 다른 주문·정지·전부 정리가 없다
- 계좌 실제 수량 ≤ 목표 최대치 + 외부 체결 절댓값 합(중복 매수가 있으면 넘는다)
- 거래소에 닿은 모든 주문은 원장에 있다(잃어버린 의도 없음), 같은 의도는 한 번만
- 전부 정리 완료 표시 순간 실제 잔량 0(그동안 외부 체결이 없었을 때)
기본 150개 시드 × 80단계. PERP_SEQ_SEEDS·PERP_SEQ_STEPS로 늘릴 수 있다(명세 제안: 1,000 × 100)."""
import os
import random

import pytest

from perp_bot import live, order_engine
from perp_bot.order_store import Store
from tests.order_fakes import Bot, Venue, state

SEEDS = int(os.environ.get("PERP_SEQ_SEEDS", "150"))
STEPS = int(os.environ.get("PERP_SEQ_STEPS", "80"))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "STATE", tmp_path / "live_state.json")
    monkeypatch.setattr(live, "PAPER", tmp_path / "live_paper.json")
    monkeypatch.setattr(live, "SIMS", tmp_path / "sims")
    for k in ("PERP_LIVE", "HL_ACCOUNT_ADDRESS", "HL_API_PRIVATE_KEY", "PERP_MAX_TOTAL_USD"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


class Checked(Venue):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.ledger = None
        self.bot = None
        self.bad = []

    def order(self, coin, dq, cloid=None):
        if self.ledger is not None:
            s = Store(self.ledger, "paper")
            other = [o for o in s.orders(("UNKNOWN", "REVIEW", "DISPATCHING")) if o["cloid"] != cloid]
            s.close()
            if other:
                self.bad.append(f"분 {self.clock}: 결과 모르는 주문이 있는데 위험 증가 {coin} {dq}")
            if self.bot and (self.bot.st.get("flatten") or self.bot.st.get("killed")):
                self.bad.append(f"분 {self.clock}: 정리·정지 중 위험 증가 {coin} {dq}")
        return super().order(coin, dq, cloid)


def _run(env, monkeypatch, seed):
    rnd = random.Random(seed)
    state(env)
    v = Checked()
    targets = [{"LINK": 0.06}, {"LINK": 0.03, "ETH": 0.1}, {"ETH": 0.2}, {"LINK": -0.06}, {}]
    bot = Bot(env, v, monkeypatch, rnd.choice(targets[:3]))
    v.bot = bot
    cap = {"LINK": 3.0, "ETH": 2.0}
    ext = {}
    ext_since_flat = False
    for m in range(STEPS):
        if v.ledger is None and bot.st.get("_file"):
            v.ledger = str(order_engine.ledger_path(bot.st))
        r = rnd.random()
        if r < 0.10:
            v.set(lose=1)
        elif r < 0.16:
            v.set(frac=[rnd.choice([0.0, 0.5, 1 / 3])])
        elif r < 0.24:
            v.set(pos_lag=rnd.choice([0, 0, 2, 5, 16]))
        elif r < 0.30:
            v.set(fills_lag=rnd.choice([0, 3, 20]))
        elif r < 0.36:
            v.set(status_lag=rnd.choice([0, 2, 8]))
        elif r < 0.40:
            v.set(status_down=rnd.random() < 0.5)
        elif r < 0.43:
            v.at(m)
            q = rnd.choice([-0.5, 0.5])
            v.external("LINK", q)
            ext["LINK"] = ext.get("LINK", 0.0) + abs(q)
            ext_since_flat = True
        elif r < 0.49:
            bot.restart()
        elif r < 0.53:
            bot.w = None
            ext_since_flat = False
            for _ in range(rnd.choice([1, 2])):              # 같은 명령 중복
                live.close_all(bot.st, v, "수동 전부 정리")
        elif r < 0.60:
            bot.w = rnd.choice(targets)
            bot.st["last_day"] = ""
        elif r < 0.63:
            v.set(liquidity=rnd.choice([None, 0.5]))
        elif r < 0.66:
            v.set(pos_fail=rnd.choice([1, 3]))
        elif r < 0.70:
            v.set(garble=1)                                  # 다음 주문 응답 본문 깨짐(체결은 됨)
        elif r < 0.73:
            bot.crash()                                      # 장부(JSON)를 저장하지 못하고 죽음
        if m % 17 == 16:
            v.set(status_down=False, status_lag=0, pos_lag=0, fills_lag=0, liquidity=None)   # 증거 복구 구간
        bot.tick(m)
        if bot.done_truth and not ext_since_flat:
            assert not bot.done_truth[-1], f"seed {seed} 분 {m}: 전부 정리 완료 표시인데 실제 {bot.done_truth[-1]}"
        bot.done_truth.clear()
        for c, q in v.truth.items():
            # 다시 맞추기는 계좌 전체를 목표에 맞추므로 외부 체결까지 흡수한다 → 실제 ≤ 목표 최대 + 외부 체결 절댓값 합
            assert abs(q) <= cap.get(c, 0.0) + ext.get(c, 0.0) + 1e-6, f"seed {seed} 분 {m}: {c} 실제 {q} 외부 {ext}"
    assert not v.bad, f"seed {seed}: {v.bad[:3]}"
    s = Store(v.ledger, "paper")
    mine = {o["cloid"] for o in s.orders()}
    s.close()
    lost = [x for x in v.s["sent"] if x[3] not in mine]
    assert not lost, f"seed {seed}: 원장에 없는 주문 {lost[:3]}"
    return v, bot


@pytest.mark.parametrize("seed", range(SEEDS))
def test_random_sequences_keep_invariants(env, monkeypatch, seed):
    _run(env, monkeypatch, seed)
