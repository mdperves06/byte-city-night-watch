"""Metamorphic test: a random night delivered in order and delivered in shuffled waves
(stagger <= 100 ms, duplicates mixed in) must produce identical answers for every seq."""
import asyncio
import json
import random
import uuid

import httpx
import pytest

from nightwatch.app import app

RULES = {"version": "M", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [
    {"id": "R-ATO", "priority": 10, "enabled": True,
     "text": "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and either the amount is 20000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules."},
    {"id": "R-LOG", "priority": 20, "enabled": True,
     "text": "If the customer has failed to log in 2 or more times in the 45 minutes before this event, hold it for the analysts as an account takeover, and keep checking the rest."},
    {"id": "R-MULE", "priority": 30, "enabled": True,
     "text": "Hold it as mule activity and keep checking the rest when the number of different accounts that sent transfers to the same payee account in the 30 minutes before this event, this one included, is 2 or more."},
]}


def make_night(sid, rnd):
    custs = [{"id": f"C-{i}", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
              "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Dhaka"} for i in range(3)]
    accts = [{"account_id": f"A-{i}", "customer_id": f"C-{i}", "balance": 60000} for i in range(3)]
    evs = [{"type": "SESSION_START", "config": {"night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00", "hold_capacity_per_hour": 2, "gap_timeout_ms": 1500,
            "accounts": accts, "rules": RULES}}]
    for _ in range(40):
        i = rnd.randrange(3)
        k = rnd.random()
        if k < 0.2:
            evs.append({"type": "LOGIN", "customer": custs[i], "device_id": f"D-{i}", "geo": "Dhaka", "success": rnd.random() < 0.5})
        elif k < 0.28:
            evs.append({"type": "SIM_SWAP", "customer": custs[i]})
        elif k < 0.36 and len(evs) > 3:
            evs.append({"type": "ANALYST_VERDICT", "ref_seq": rnd.randrange(2, len(evs) + 1), "verdict": rnd.choice(["FRAUD", "LEGIT"])})
        elif k < 0.42:
            evs.append({"type": "SALARY_CREDIT", "customer": custs[i], "account_id": f"A-{i}", "amount": rnd.randrange(1, 9000), "source": "X"})
        else:
            j = rnd.randrange(3)
            evs.append({"type": "TRANSFER", "customer": custs[i], "account_id": f"A-{i}", "amount": rnd.choice([500, 5000, 25000]),
                        "rail": rnd.choice(["NPSB", "INTERNAL"]), "device_id": f"D-{i}", "geo": "Dhaka",
                        "counterparty": {"account_id": f"A-{j}" if j != i else "X-77", "bank": "B", "name": "N",
                                         "first_seen": rnd.choice([None, "2026-01-01"])}})
    evs.append({"type": "SESSION_END"})
    out = []
    for n, e in enumerate(evs, start=1):
        ts = f"2026-12-10T{22 + (n * 3) // 60:02d}:{(n * 3) % 60:02d}:00+06:00"
        out.append({"session_id": sid, "seq": n, "ts": ts, "received_at": ts, **e})
    return out


async def deliver_in_order(c, evs):
    res = {}
    for e in evs:
        r = await c.post("/decide", content=json.dumps(e))
        res[e["seq"]] = (r.status_code, r.json())
    return res


async def deliver_in_waves(c, evs, rnd):
    res = {}
    r = await c.post("/decide", content=json.dumps(evs[0]))
    res[1] = (r.status_code, r.json())
    i = 1
    while i < len(evs):
        wave = evs[i:i + rnd.randrange(1, 6)]
        order = wave[:]
        rnd.shuffle(order)
        if rnd.random() < 0.5:
            order.append(rnd.choice(wave))  # a duplicate inside the wave

        async def send(e, delay):
            await asyncio.sleep(delay)
            r = await c.post("/decide", content=json.dumps(e))
            return e["seq"], (r.status_code, r.json())

        got = await asyncio.gather(*[send(e, k * rnd.uniform(0, 0.025)) for k, e in enumerate(order)])
        for seq, val in got:
            if seq in res:
                assert res[seq] == val, f"duplicate of seq {seq} answered differently"
            res[seq] = val
        i += len(wave)
    return res


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.parametrize("seed", [1, 2, 3, 4])
async def test_shuffled_waves_match_in_order(seed):
    rnd = random.Random(seed)
    base = make_night("S-ref", random.Random(seed))
    sid_a = "IN-" + uuid.uuid4().hex[:6]
    a = [dict(e, session_id=sid_a) for e in base]
    sid_b = "OOO-" + uuid.uuid4().hex[:6]
    b = [dict(e, session_id=sid_b) for e in base]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=20) as c:
        ra, rb = await asyncio.gather(deliver_in_order(c, a), deliver_in_waves(c, b, rnd))
    assert ra == rb
    decisions = {v[1].get("decision") for v in ra.values()}
    assert {"APPROVE", "ACK"} <= decisions
