"""Engine semantics straight from the spec: windows, current-event inclusion, verdicts, capacity, facts."""
from nightwatch.engine import Session

CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
        "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Dhaka"}
CUST2 = dict(CUST, id="C-2")


def T(h, m, s=0, day=10):
    return f"2026-12-{day:02d}T{h:02d}:{m:02d}:{s:02d}+06:00"


def L(f, op, v=None):
    return {"fact": f, "op": op, "value": v}


def rule(rid, when, dec="HOLD", reason="MULE_ACTIVITY", freeze=False, stop=False, prio=10):
    return {"id": rid, "priority": prio, "when": when,
            "then": {"decision": dec, "reason": reason, "freeze": freeze}, "stop": stop}


class Night:
    def __init__(self, rules=(), cap=5, default=("APPROVE", "NONE")):
        self.s = Session({"hold_capacity_per_hour": cap, "gap_timeout_ms": 1500,
                          "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                                       {"account_id": "A-2", "customer_id": "C-2", "balance": 1000}]})
        self.s.set_ruleset({"default": {"decision": default[0], "reason": default[1]}},
                           sorted(rules, key=lambda r: (r["priority"], r["id"])))
        self.seq = 1

    def send(self, typ, ts, **kw):
        self.seq += 1
        ev = {"session_id": "S", "seq": self.seq, "type": typ, "ts": ts, "received_at": ts, "customer": CUST}
        ev.update(kw)
        return self.s.process(ev)

    def tr(self, ts, amount=100, cp="X-1", first_seen=None, rail="NPSB", acct="A-1", cust=CUST, **kw):
        return self.send("TRANSFER", ts, account_id=acct, customer=cust, amount=amount, rail=rail, device_id="D-1",
                         geo="Dhaka", counterparty={"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen}, **kw)

    def card(self, ts, amount=50, card="K-1"):
        return self.send("CARD_TXN", ts, account_id="A-1", amount=amount, card_id=card,
                         merchant={"id": "M", "category": "G", "country": "BD"}, entry_mode="ONLINE")


def test_window_edges_inclusive_and_current_excluded():
    n = Night([rule("R", L("f.out_count_10m", "gte", 99))])
    n.tr(T(23, 0, 0))
    n.tr(T(23, 0, 1))
    b = n.tr(T(23, 10, 0))
    assert b["facts"]["f.out_count_10m"] == 2          # t-10m exactly is inside
    b = n.tr(T(23, 10, 1))
    assert b["facts"]["f.out_count_10m"] == 2          # 23:00:00 just left; current never counts


def test_sum_inc_vs_not_inc():
    n = Night([rule("R1", L("f.out_sum_30m_inc", "gte", 10**9)), rule("R2", L("f.out_sum_30m", "gte", 10**9))])
    n.tr(T(23, 0), amount=300)
    b = n.tr(T(23, 5), amount=700)
    assert b["facts"] == {"f.out_sum_30m_inc": 1000, "f.out_sum_30m": 300}


def test_distinct_senders_current_counts_and_dedup():
    n = Night([rule("R", L("f.cp_senders_30m", "gte", 99)), rule("P", L("f.payers_60m", "gte", 99))])
    n.tr(T(23, 0), cp="X-9")
    n.tr(T(23, 1), cp="X-9")
    b = n.tr(T(23, 2), cp="X-9", acct="A-2", cust=CUST2, amount=10)
    assert b["facts"]["f.cp_senders_30m"] == 2          # A-1 once + current A-2
    assert b["facts"]["f.payers_60m"] == 1              # current does not count


def test_cust_amt_skips_logins_without_amount():
    n = Night([rule("R", L("f.cust_amt_60m", "gte", 10**9))])
    n.send("LOGIN", T(23, 0), device_id="D", geo="Dhaka", success=True)
    n.tr(T(23, 1), amount=400)
    b = n.tr(T(23, 2), amount=1)
    assert b["facts"]["f.cust_amt_60m"] == 400


def test_last_memo_missing_when_latest_has_none():
    n = Night([rule("R", L("f.last_memo", "is_missing"))])
    n.tr(T(23, 0), memo="old note")
    n.tr(T(23, 1))
    b = n.tr(T(23, 2), memo="x")
    assert b["facts"]["f.last_memo"] is None and b["decision"] == "HOLD"


def test_minutes_since_rounds_down():
    n = Night([rule("R", L("f.mins_since_sim_swap", "lte", 0))])
    n.send("SIM_SWAP", T(23, 0, 0))
    b = n.tr(T(23, 1, 59))
    assert b["facts"]["f.mins_since_sim_swap"] == 1


def test_rules_update_feature_sees_older_history():
    n = Night([])
    n.send("LOGIN", T(23, 0), device_id="D", geo="G", success=False)
    n.send("LOGIN", T(23, 1), device_id="D", geo="G", success=False)
    n.s.set_ruleset({"default": {"decision": "APPROVE", "reason": "NONE"}},
                    [rule("R", L("f.failed_logins_45m", "gte", 2))])
    b = n.tr(T(23, 10))
    assert b["facts"] == {"f.failed_logins_45m": 2} and b["decision"] == "HOLD"


def test_facts_not_applicable_are_null_disabled_absent_event_fields_absent():
    n = Night([rule("R", {"all": [L("f.card_count_10m", "gte", 1), L("event.amount", "gte", 1),
                                  L("txn.geo_is_home", "eq", True), L("UNDEFINED:x", "eq", 1)]})])
    b = n.tr(T(23, 0))
    assert b["facts"] == {"f.card_count_10m": None, "txn.geo_is_home": True}
    b = n.card(T(23, 1))
    assert b["facts"] == {"f.card_count_10m": 0, "txn.geo_is_home": None}


def test_not_and_neq_on_missing():
    n = Night([rule("N", {"not": L("f.card_max_30m", "neq", 5)}, dec="DECLINE"),
               rule("M", L("f.card_max_30m", "neq", 5), dec="HOLD", prio=20)])
    b = n.tr(T(23, 0))
    assert b["matched_rules"] == ["N"] and b["decision"] == "DECLINE"


def test_stop_rule_not_matched_has_no_effect_and_strictest_wins():
    n = Night([rule("A", L("event.amount", "gte", 10**9), dec="DECLINE", stop=True, prio=1),
               rule("B", L("event.amount", "gte", 1), dec="APPROVE", reason="NONE", prio=2),
               rule("C", L("event.amount", "gte", 1), dec="HOLD", reason="CARD_TESTING", prio=3),
               rule("D", L("event.amount", "gte", 1), dec="HOLD", reason="CARD_TESTING", prio=3, stop=True),
               rule("E", L("event.amount", "gte", 1), dec="DECLINE", prio=4)])
    b = n.tr(T(23, 0))
    assert b["matched_rules"] == ["B", "C", "D"] and b["decision"] == "HOLD" and b["reason_codes"] == ["CARD_TESTING"]


def test_hold_capacity_per_dhaka_hour_and_default_hold():
    n = Night([], cap=1, default=("HOLD", "NONE"))
    assert n.tr(T(23, 59, 59))["decision"] == "HOLD"
    b = n.tr(T(23, 59, 59 if False else 59).replace(":59+", ":59+"))
    assert b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert n.tr(T(0, 0, 0, day=11))["decision"] == "HOLD"


def test_verdicts():
    n = Night([rule("R", L("event.amount", "gte", 500))])
    b = n.tr(T(23, 0), amount=600, rail="INTERNAL", cp="A-2")            # seq 2 HOLD internal
    assert b["decision"] == "HOLD" and b["balance_after"] == 99400
    n.send("ANALYST_VERDICT", T(23, 1), ref_seq=2, verdict="FRAUD")      # release, payee marked
    assert n.s.available("A-1") == 100000 and n.s.available("A-2") == 1000
    n.send("ANALYST_VERDICT", T(23, 2), ref_seq=2, verdict="LEGIT")      # already resolved: nothing
    assert n.s.available("A-1") == 100000
    n.send("ANALYST_VERDICT", T(23, 3), ref_seq=99, verdict="LEGIT")     # future: nothing
    b = n.tr(T(23, 4), amount=10)                                         # approved
    n.send("ANALYST_VERDICT", T(23, 5), ref_seq=b and n.seq, verdict="LEGIT")
    assert n.s.available("A-1") == 99990
    assert "A-2" in n.s.fraud_payees


def test_legit_internal_credits_receiver_and_approve_internal_immediate():
    n = Night([rule("R", L("event.amount", "gte", 500))])
    n.tr(T(23, 0), amount=600, rail="INTERNAL", cp="A-2")
    n.send("ANALYST_VERDICT", T(23, 1), ref_seq=2, verdict="LEGIT")
    assert n.s.available("A-1") == 99400 and n.s.available("A-2") == 1600
    n.tr(T(23, 2), amount=100, rail="INTERNAL", cp="A-2")
    assert n.s.available("A-2") == 1700


def test_fraud_verdict_on_declined_transfer_marks_payee():
    n = Night([rule("D", L("event.amount", "gte", 1), dec="DECLINE"),
               rule("F", L("counterparty.confirmed_fraud", "eq", True), reason="ACCOUNT_TAKEOVER", prio=5)])
    b = n.tr(T(23, 0), cp="X-BAD")
    assert b["decision"] == "DECLINE" and b["facts"]["counterparty.confirmed_fraud"] is False
    n.send("ANALYST_VERDICT", T(23, 1), ref_seq=2, verdict="FRAUD")
    b = n.tr(T(23, 2), cp="X-BAD")
    assert b["facts"]["counterparty.confirmed_fraud"] is True and b["matched_rules"] == ["F", "D"]


def test_freeze_then_declines_but_money_in_still_credits():
    n = Night([rule("F", L("event.amount", "gte", 5000), dec="DECLINE", freeze=True, stop=True)])
    b = n.tr(T(23, 0), amount=5000)
    assert b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    b = n.tr(T(23, 1), amount=1)
    assert b["reason_codes"] == ["ACCOUNT_FROZEN"] and b["matched_rules"] == [] and "facts" not in b
    b = n.send("SALARY_CREDIT", T(23, 2), account_id="A-1", amount=50, source="X")
    assert b["decision"] == "APPROVE" and b["balance_after"] == 100050


def test_insufficient_funds_uses_available_after_holds():
    n = Night([rule("R", L("event.amount", "gte", 600))])
    n.tr(T(23, 0), amount=600, acct="A-2", cust=CUST2)                  # HOLD reserves 600 of 1000
    b = n.tr(T(23, 1), amount=500, acct="A-2", cust=CUST2)
    assert b["reason_codes"] == ["INSUFFICIENT_FUNDS"] and b["balance_after"] == 400
    b = n.tr(T(23, 2), amount=400, acct="A-2", cust=CUST2)
    assert b["decision"] == "APPROVE" and b["balance_after"] == 0


def test_first_seen_days_dhaka_calendar_and_balance_fact():
    n = Night([rule("R", {"all": [L("counterparty.first_seen_days", "gte", 0), L("account.balance", "gte", 0),
                                  L("txn.hour", "gte", 0), L("txn.amount_pct_of_monthly_avg", "gte", 0)]})])
    b = n.tr(T(0, 30, day=11), first_seen="2026-12-10", amount=45001)
    assert b["facts"] == {"counterparty.first_seen_days": 1, "account.balance": 100000, "txn.hour": 0,
                          "txn.amount_pct_of_monthly_avg": 150}


def test_contains_any_bangla_nfc_and_strict_types():
    n = Night([rule("R", L("event.memo", "contains_any", ["\u09a1\u09bc"])),
               rule("B", L("counterparty.is_new", "eq", 1), dec="DECLINE", prio=5)])
    b = n.tr(T(23, 0), memo="ABC ড়")  # precomposed vs decomposed after NFC
    assert b["decision"] == "HOLD" and b["matched_rules"] == ["R"]
