import asyncio
import copy
import json
import time
import uuid

import httpx
import pytest

from nightwatch.app import app
from nightwatch.compiler import compile_rule
from nightwatch.engine import eval_leaf

CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
        "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Rajshahi"}
CUST2 = dict(CUST, id="C-2")


def ts(minute, hour=23):
    return f"2026-12-10T{hour:02d}:{minute:02d}:00+06:00"


def ruleset(*rules, default=("APPROVE", "NONE")):
    return {"version": "v", "default": {"decision": default[0], "reason": default[1]},
            "rules": [{"id": rid, "priority": p, "enabled": en, "text": t} for rid, p, en, t in rules]}


def start(sid, rules, cap=5, accounts=None):
    return {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0, 22), "received_at": ts(0, 22),
            "config": {"night_start": ts(0, 22), "night_end": "2026-12-11T04:00:00+06:00",
                       "hold_capacity_per_hour": cap, "gap_timeout_ms": 1500,
                       "accounts": accounts or [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                                                {"account_id": "A-2", "customer_id": "C-2", "balance": 5000}],
                       "rules": rules}}


def transfer(sid, seq, minute, amount, cp="X-9", first_seen=None, rail="NPSB", acct="A-1", cust=CUST, **kw):
    e = {"session_id": sid, "seq": seq, "type": "TRANSFER", "ts": ts(minute), "received_at": ts(minute),
         "customer": cust, "account_id": acct, "amount": amount, "rail": rail, "device_id": "D-1",
         "geo": "Dhaka", "counterparty": {"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen}}
    e.update(kw)
    return e


def ev(sid, seq, typ, minute, **kw):
    e = {"session_id": sid, "seq": seq, "type": typ, "ts": ts(minute), "received_at": ts(minute), "customer": CUST}
    e.update(kw)
    return e


@pytest.fixture
def anyio_backend():
    return "asyncio"


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=20)


def sid():
    return "S-" + uuid.uuid4().hex[:8]


async def post(c, body):
    r = await c.post("/decide", content=json.dumps(body) if not isinstance(body, (bytes, str)) else body)
    return r.status_code, r.json()


# ------------------------------------------------------------------ compiler
def test_compile_variants():
    r = compile_rule("If the customer is aged 60 or more and the amount is more than 20000 Taka, hold it for the analysts as a social engineering scam, and keep checking the rest.")
    assert r["when"] == {"all": [{"fact": "event.customer.age_band", "op": "eq", "value": "60+"},
                                 {"fact": "event.amount", "op": "gt", "value": 20000}]}
    assert r["then"]["decision"] == "HOLD" and r["then"]["reason"] == "SOCIAL_ENGINEERING_SCAM" and r["stop"] is False
    r = compile_rule('Approve it with no fraud reason when the memo contains any of these, ignoring case: "salary", "বেতন", and don\'t check any further rules.')
    assert r["when"] == {"fact": "event.memo", "op": "contains_any", "value": ["salary", "বেতন"]}
    assert r["stop"] is True and r["then"]["reason"] == "NONE"
    r = compile_rule("If it is not the case that the transfer is sent by RTGS, decline it as mule activity and keep checking the rest.")
    assert r["when"] == {"not": {"fact": "event.rail", "op": "eq", "value": "RTGS"}}
    r = compile_rule("If the number of failed logins of the customer in the 15 minutes before this event is 2 or more, hold it as an account takeover, and keep checking the rest.")
    assert r["when"]["fact"].startswith("UNDEFINED")
    r = compile_rule('If the merchant category is one of "GAMING", "CRYPTO" or "GIFT CARDS", decline it as card testing, and keep checking the rest.')
    assert r["when"] == {"fact": "event.merchant.category", "op": "in", "value": ["GAMING", "CRYPTO", "GIFT CARDS"]}
    r = compile_rule("If whether the payee is new equals the number 1, decline it as mule activity, and keep checking the rest.")
    assert r["when"] == {"fact": "counterparty.is_new", "op": "eq", "value": 1}
    r = compile_rule("If the number of different MFS agents used by this account for MFS cash-outs in the 90 minutes before this event, including this one, is 3 or more, hold it as mule activity and keep checking the rest.")
    assert r["when"] == {"fact": "f.agents_90m", "op": "gte", "value": 3}
    r = compile_rule("If the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 60 minutes before this one is 100000 or more, decline it as an account takeover, and keep checking the rest.")
    assert r["when"] == {"fact": "f.out_sum_60m", "op": "gte", "value": 100000}
    r = compile_rule("If the payee is missing or null, approve it with no fraud reason and keep checking the rest.")
    assert r["when"]["op"] == "is_missing"


# ------------------------------------------------------------------ operators
def test_operators_strict():
    assert eval_leaf("eq", True, 1) is False
    assert eval_leaf("neq", None, 5) is False
    assert eval_leaf("not_in", None, [1]) is False
    assert eval_leaf("not_in", 3, []) is True
    assert eval_leaf("in", 3, []) is False
    assert eval_leaf("gte", True, 1) is False
    assert eval_leaf("in", 1, [True, "1"]) is False
    assert eval_leaf("contains_any", "ক়খ HELLO", ["hello"]) is True
    assert eval_leaf("contains_any", "x", [""]) is True
    assert eval_leaf("contains_any", 5, ["5"]) is False
    assert eval_leaf("contains_any", "x", []) is False
    assert eval_leaf("is_missing", None, None) is True


# ------------------------------------------------------------------ HTTP
@pytest.mark.anyio
async def test_validation_codes():
    s = sid()
    async with client() as c:
        assert await post(c, b"{not json") == (400, {"error": "MALFORMED_JSON"})
        assert await post(c, b"[1]") == (400, {"error": "MALFORMED_JSON"})
        assert (await post(c, transfer(s, 2, 1, 100)))[1] == {"error": "UNKNOWN_SESSION"}
        assert (await post(c, start(s, ruleset())))[0] == 200
        bad = transfer(s, 2, 1, 100); del bad["amount"]
        assert (await post(c, bad))[1] == {"error": "MISSING_FIELD"}
        bad = transfer(s, 2, 1, 100); bad["counterparty"] = {"account_id": "X", "bank": "B", "name": "N"}
        assert (await post(c, bad))[1] == {"error": "MISSING_FIELD"}
        assert (await post(c, transfer(s, 2, 1, 100, memo=None)))[0] == 200
        assert (await post(c, transfer(s, 3, 2, True)))[1] == {"error": "INVALID_FIELD"}
        assert (await post(c, transfer(s, 3, 2, 0)))[1] == {"error": "INVALID_FIELD"}
        assert (await post(c, transfer(s, 3, 2, 10, rail="SWIFT")))[1] == {"error": "INVALID_FIELD"}
        bad = transfer(s, 3, 2, 10); bad["ts"] = "2026-12-10 23:02:00"
        assert (await post(c, bad))[1] == {"error": "INVALID_FIELD"}
        bad = transfer(s, 3, 2, 10); bad["type"] = "WIRE"
        assert (await post(c, bad))[1] == {"error": "UNKNOWN_TYPE"}
        assert (await post(c, transfer(s, 3, 2, 10, acct="A-404")))[1] == {"error": "UNKNOWN_ACCOUNT"}
        assert (await post(c, transfer(s, 3, 2, 10, rail="INTERNAL", cp="A-404")))[1] == {"error": "UNKNOWN_ACCOUNT"}
        bad = ev(s, 3, "LOGIN", 2, device_id="D", geo="G", success=1)
        assert (await post(c, bad))[1] == {"error": "INVALID_FIELD"}
        # seq 3 still free after all the 400s
        st, b = await post(c, transfer(s, 3, 2, 10, extra_field="ignored"))
        assert st == 200 and b["decision"] == "APPROVE"


@pytest.mark.anyio
async def test_duplicates_mismatch_and_rules_change():
    s = sid()
    rs = ruleset(("R1", 1, True, "If the amount is 1000 Taka or more, hold it as mule activity, and keep checking the rest."))
    async with client() as c:
        await post(c, start(s, rs))
        st, b1 = await post(c, transfer(s, 2, 1, 2000))
        assert b1["decision"] == "HOLD" and b1["balance_after"] == 98000
        upd = {"session_id": s, "seq": 3, "type": "RULES_UPDATE", "ts": ts(2), "received_at": ts(2), "rules": ruleset()}
        assert (await post(c, upd))[0] == 200
        dup = transfer(s, 2, 1, 2000); dup["received_at"] = ts(9)
        assert await post(c, dup) == (200, b1)
        assert await post(c, transfer(s, 2, 1, 2001)) == (409, {"error": "PAYLOAD_MISMATCH"})
        st, b = await post(c, transfer(s, 4, 3, 2000))
        assert b["decision"] == "APPROVE" and b["balance_after"] == 96000


@pytest.mark.anyio
async def test_gap_timeout_and_stale():
    s = sid()
    async with client() as c:
        await post(c, start(s, ruleset()))
        t0 = time.monotonic()
        st, b = await post(c, transfer(s, 3, 2, 100))  # seq 2 lost
        assert st == 200 and 1.4 < time.monotonic() - t0 < 4
        assert await post(c, ev(s, 2, "SIM_SWAP", 1)) == (409, {"error": "STALE_SEQ"})
        # ooo wave: 5 then 4 within stagger
        async def late4():
            await asyncio.sleep(0.08)
            return await post(c, transfer(s, 4, 4, 100))
        r5, (st4, b4) = await asyncio.gather(post(c, transfer(s, 5, 5, 100)), late4())
        r = [r5]
        assert st4 == 200 and b4["balance_after"] == 99800
        assert r[0][1]["balance_after"] == 99700


@pytest.mark.anyio
async def test_concurrent_withdrawals_no_overdraft():
    s = sid()
    async with client() as c:
        await post(c, start(s, ruleset()))
        evs = [transfer(s, i + 2, 1, 1000, acct="A-2", cust=CUST2) for i in range(30)]
        res = await asyncio.gather(*[post(c, e) for e in reversed(evs)])
        dec = [b["decision"] for _, b in res]
        assert dec.count("APPROVE") == 5 and dec.count("DECLINE") == 25
        assert all(b["balance_after"] >= 0 for _, b in res)


@pytest.mark.anyio
async def test_hold_capacity_freeze_internal_and_verdicts():
    s = sid()
    rs = ruleset(("R-H", 10, True, "If the amount is 500 Taka or more, hold it for the analysts as mule activity, and keep checking the rest."),
                 ("R-D", 20, True, "If the amount is 90000 Taka or more, decline it as an account takeover, freeze the account, and don't check any further rules."),
                 ("R-X", 5, False, "If the amount is 1 or more, decline it as card testing and don't check any further rules."))
    async with client() as c:
        await post(c, start(s, rs, cap=1))
        st, b = await post(c, transfer(s, 2, 1, 1000, rail="INTERNAL", cp="A-2"))
        assert b["decision"] == "HOLD" and b["balance_after"] == 99000 and b["facts"] == {}
        st, b = await post(c, transfer(s, 3, 2, 1000))
        assert b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"] and b["matched_rules"] == ["R-H"]
        assert b["balance_after"] == 98000
        await post(c, ev(s, 4, "ANALYST_VERDICT", 3, ref_seq=2, verdict="LEGIT"))
        st, b = await post(c, {"session_id": s, "seq": 5, "type": "SALARY_CREDIT", "ts": ts(4), "received_at": ts(4),
                               "customer": CUST2, "account_id": "A-2", "amount": 1, "source": "X"})
        assert b["balance_after"] == 6001  # 5000 + 1000 internal (LEGIT) + 1
        st, b = await post(c, transfer(s, 6, 5, 95000))
        assert b["decision"] == "DECLINE" and b["matched_rules"] == ["R-H", "R-D"]
        assert b["reason_codes"] == ["MULE_ACTIVITY", "ACCOUNT_TAKEOVER"]
        assert b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
        st, b = await post(c, transfer(s, 7, 6, 10))
        assert b["reason_codes"] == ["ACCOUNT_FROZEN"] and b["actions"] == [] and b["balance_after"] == 98000


@pytest.mark.anyio
async def test_fraud_verdict_marks_payee_and_features():
    s = sid()
    rs = ruleset(("R-F", 10, True, "If the payee has been confirmed as a fraudster by the analysts, decline it as mule activity and don't check any further rules."),
                 ("R-C", 20, True, "If the account made 2 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, hold it as an account takeover, and keep checking the rest."))
    async with client() as c:
        await post(c, start(s, rs))
        st, b = await post(c, transfer(s, 2, 0, 100, cp="X-BAD"))
        assert b["facts"] == {"counterparty.confirmed_fraud": False, "f.out_count_10m": 0}
        await post(c, ev(s, 3, "ANALYST_VERDICT", 1, ref_seq=2, verdict="FRAUD"))
        st, b = await post(c, transfer(s, 4, 10, 100, cp="X-BAD"))
        assert b["decision"] == "DECLINE" and b["facts"]["counterparty.confirmed_fraud"] is True
        assert b["facts"]["f.out_count_10m"] == 1  # seq 2 at minute 0 is exactly on the window edge
        st, b = await post(c, transfer(s, 5, 11, 100, cp="X-OK"))
        assert b["facts"]["f.out_count_10m"] == 1  # minute 0 now outside, minute 10 inside
        assert b["decision"] == "APPROVE"


@pytest.mark.anyio
async def test_parallel_sessions_isolated():
    async with client() as c:
        sids = [sid() for _ in range(6)]
        await asyncio.gather(*[post(c, start(x, ruleset())) for x in sids])
        res = await asyncio.gather(*[post(c, transfer(x, 2, 1, 1000 * (i + 1))) for i, x in enumerate(sids)])
        assert [b["balance_after"] for _, b in res] == [100000 - 1000 * (i + 1) for i in range(6)]


@pytest.mark.anyio
async def test_wrong_shapes_are_400_not_500():
    s = sid()
    async with client() as c:
        await post(c, start(s, ruleset()))
        for bad in (transfer(s, 2, 1, 10, rail={}), transfer(s, 2, 1, 10, rail=[1]), transfer(s, 2, 1, 10, customer="C-1"),
                    transfer(s, 2, 1, 10, counterparty=[]), transfer(s, 2, 1, 1.0), transfer(s, 2, 1, 10, memo=5)):
            st, b = await post(c, bad)
            assert st == 400, (bad, b)
        assert (await post(c, {"session_id": s, "seq": 2, "type": {"x": 1}, "ts": ts(1), "received_at": ts(1)}))[0] == 400
