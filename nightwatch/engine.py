"""Night Watch decision engine: facts, features, rule evaluation and bank mechanics.

Everything here runs under the owning session's lock, so it is plain synchronous code.
"""
from __future__ import annotations

import unicodedata
from datetime import datetime, date

MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY = MONEY_IN | MONEY_OUT
OUT4 = frozenset(MONEY_OUT)

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
RANK = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}

BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}

# ---------------------------------------------------------------- feature table
# kind: count | sum | max | distinct:<field> | latest:<field> | since
# key: account | customer | card | device | payee
# filt: None | "failed" | "success" | "big" (amount >= 10000) | "small" (amount <= 100) | "newpayee"
def _f(kind, types, key, window=None, inc=False, filt=None):
    return {"kind": kind, "types": frozenset(types), "key": key, "window": window, "inc": inc, "filt": filt}

FEATURES = {
    "f.agents_90m": _f("distinct:agent_id", {"MFS_CASHOUT"}, "account", 90, True),
    "f.bills_20m": _f("count", {"BILL_PAY"}, "account", 20),
    "f.card_30m": _f("count", {"CARD_TXN"}, "card", 30),
    "f.card_cnt_5m": _f("count", {"CARD_TXN"}, "card", 5),
    "f.card_count_10m": _f("count", {"CARD_TXN"}, "card", 10),
    "f.card_max_120m": _f("max", {"CARD_TXN"}, "card", 120, True),
    "f.card_max_30m": _f("max", {"CARD_TXN"}, "card", 30),
    "f.card_txn_15m": _f("count", {"CARD_TXN"}, "card", 15),
    "f.cash_count_60m": _f("count", {"MFS_CASHOUT"}, "customer", 60),
    "f.cash_max_45m": _f("max", {"MFS_CASHOUT"}, "account", 45),
    "f.cashouts_10m": _f("count", {"MFS_CASHOUT"}, "account", 10),
    "f.cp_senders_30m": _f("distinct:account_id", {"TRANSFER"}, "payee", 30, True),
    "f.cust_amt_60m": _f("sum", {"TRANSFER", "LOGIN"}, "customer", 60),
    "f.dev_big_60m": _f("count", {"TRANSFER", "MFS_CASHOUT"}, "device", 60, filt="big"),
    "f.dev_fail_30m": _f("count", {"LOGIN"}, "device", 30, filt="failed"),
    "f.dev_people_60m": _f("distinct:customer.id", {"LOGIN", "TRANSFER"}, "device", 60),
    "f.devices_60m": _f("distinct:device_id", {"LOGIN"}, "customer", 60),
    "f.failed_25m": _f("count", {"LOGIN"}, "customer", 25, filt="failed"),
    "f.last_memo": _f("latest:memo", {"TRANSFER"}, "account"),
    "f.last_out_memo": _f("latest:memo", {"TRANSFER", "MFS_CASHOUT"}, "account"),
    "f.last_reset_method": _f("latest:method", {"PASSWORD_RESET"}, "customer"),
    "f.mins_since_device_change": _f("since", {"DEVICE_CHANGE"}, "customer"),
    "f.mins_since_fail": _f("since", {"LOGIN"}, "customer", filt="failed"),
    "f.mins_since_login": _f("since", {"LOGIN"}, "customer", filt="success"),
    "f.mins_since_out": _f("since", OUT4, "account"),
    "f.mins_since_reset": _f("since", {"PASSWORD_RESET"}, "customer"),
    "f.mins_since_sim_swap": _f("since", {"SIM_SWAP"}, "customer"),
    "f.new_device": _f("latest:new_device_id", {"DEVICE_CHANGE"}, "customer"),
    "f.out_cnt_60m": _f("count", OUT4, "account", 60),
    "f.out_new_sum_90m": _f("sum", {"TRANSFER"}, "account", 90, filt="newpayee"),
    "f.out_sum_30m_inc": _f("sum", OUT4, "account", 30, True),
    "f.payers_60m": _f("distinct:account_id", {"TRANSFER"}, "payee", 60),
    "f.senders_15m": _f("distinct:account_id", {"TRANSFER"}, "payee", 15, True),
    "f.senders_to_cp_60m": _f("distinct:account_id", {"TRANSFER"}, "payee", 60, True),
    "f.small_card_10m": _f("count", {"CARD_TXN"}, "card", 10, filt="small"),
    "f.tr_max_60m": _f("max", {"TRANSFER"}, "account", 60),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = _f("count", {"LOGIN"}, "customer", _n, filt="failed")
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = _f("count", OUT4, "account", _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = _f("sum", OUT4, "account", _n)


def is_known_fact(name: str) -> bool:
    return name in BUILTINS or name in FEATURES


# ---------------------------------------------------------------- helpers
def parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s)


def get_path(ev: dict, path: str):
    cur = ev
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


KEY_PATH = {"account": "account_id", "customer": "customer.id", "card": "card_id",
            "device": "device_id", "payee": "counterparty.account_id"}


def same_val(a, b) -> bool:
    return type(a) is type(b) and a == b


def _filter_ok(ev: dict, filt) -> bool:
    if filt is None:
        return True
    if filt == "failed":
        return ev.get("success") is False
    if filt == "success":
        return ev.get("success") is True
    amt = ev.get("amount")
    if filt == "big":
        return type(amt) is int and amt >= 10000
    if filt == "small":
        return type(amt) is int and amt <= 100
    if filt == "newpayee":
        cp = ev.get("counterparty")
        return not isinstance(cp, dict) or cp.get("first_seen") is None
    return False


def compute_feature(name: str, ev: dict, t: datetime, history: list):
    spec = FEATURES[name]
    keyp = KEY_PATH[spec["key"]]
    kval = get_path(ev, keyp)
    if kval is None:
        return None
    kind = spec["kind"]
    win = spec["window"]

    def qualifies(h):
        if h["type"] not in spec["types"]:
            return False
        hv = get_path(h, keyp)
        if hv is None or not same_val(hv, kval):
            return False
        return _filter_ok(h, spec["filt"])

    if kind == "since" or kind.startswith("latest:"):
        for h in reversed(history):
            if qualifies(h):
                if kind == "since":
                    return int((t - h["_t"]).total_seconds() // 60)
                return get_path(h, kind.split(":", 1)[1])
        return None

    lo = t.timestamp() - win * 60
    hi = t.timestamp()
    sel = [h for h in history if qualifies(h) and lo <= h["_t"].timestamp() <= hi]
    if spec["inc"] and ev["type"] in spec["types"] and _filter_ok(ev, spec["filt"]):
        sel.append(ev)
    if kind == "count":
        return len(sel)
    if kind == "sum":
        return sum(h["amount"] for h in sel if type(h.get("amount")) is int)
    if kind == "max":
        vals = [h["amount"] for h in sel if type(h.get("amount")) is int]
        return max(vals) if vals else None
    if kind.startswith("distinct:"):
        fld = kind.split(":", 1)[1]
        seen = set()
        for h in sel:
            v = get_path(h, fld)
            if v is not None:
                seen.add((type(v).__name__, v if not isinstance(v, (dict, list)) else repr(v)))
        return len(seen)
    return None


def compute_builtin(name: str, ev: dict, t: datetime, sess) -> object:
    typ = ev["type"]
    if name.startswith("counterparty."):
        if typ != "TRANSFER":
            return None
        cp = ev["counterparty"]
        if name == "counterparty.is_new":
            return cp.get("first_seen") is None
        if name == "counterparty.first_seen_days":
            fs = cp.get("first_seen")
            if fs is None:
                return None
            return (t.date() - date.fromisoformat(fs)).days
        if name == "counterparty.confirmed_fraud":
            return cp.get("account_id") in sess.fraud_payees
        if name == "counterparty.mins_since_beneficiary_add":
            cust = get_path(ev, "customer.id")
            for h in reversed(sess.history):
                if (h["type"] == "BENEFICIARY_ADD" and same_val(get_path(h, "customer.id"), cust)
                        and same_val(get_path(h, "beneficiary.account_id"), cp.get("account_id"))):
                    return int((t - h["_t"]).total_seconds() // 60)
            return None
    if typ not in MONEY_OUT:
        return None
    if name == "account.balance":
        return sess.available(ev["account_id"])
    if name == "txn.hour":
        return t.hour
    if name == "txn.geo_is_home":
        if "geo" not in ev or ev.get("geo") is None:
            return None
        return ev["geo"] == get_path(ev, "customer.home_geo")
    if name == "txn.amount_pct_of_monthly_avg":
        avg = get_path(ev, "customer.avg_monthly_out")
        avg = avg if type(avg) is int else 0
        return (ev["amount"] * 100) // max(1, avg)
    return None


# ---------------------------------------------------------------- evaluation
def _nfc_lower(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def _is_num(x) -> bool:
    return type(x) is int or (type(x) is float)


def eval_leaf(op: str, fact, value) -> bool:
    if op == "is_missing":
        return fact is None
    if fact is None:
        return False
    if op in ("eq", "neq"):
        if isinstance(value, bool) or isinstance(fact, bool):
            ok = type(value) is bool and type(fact) is bool
        elif _is_num(value) or _is_num(fact):
            ok = _is_num(value) and _is_num(fact)
        else:
            ok = type(value) is type(fact)
        if not ok:
            return False
        return (fact == value) if op == "eq" else (fact != value)
    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_num(fact) and _is_num(value)):
            return False
        return {"gt": fact > value, "gte": fact >= value, "lt": fact < value, "lte": fact <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        hit = any(eval_leaf("eq", fact, v) for v in value)
        if op == "in":
            return hit
        # not_in: true when fact equals none of the elements (fact present)
        return not hit
    if op == "contains_any":
        if type(fact) is not str or not isinstance(value, list):
            return False
        f = _nfc_lower(fact)
        return any(type(v) is str and _nfc_lower(v) in f for v in value)
    return False


def eval_cond(cond, getfact) -> bool:
    if "all" in cond:
        return all(eval_cond(c, getfact) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, getfact) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], getfact)
    return eval_leaf(cond["op"], getfact(cond["fact"]), cond.get("value"))


def facts_in(cond, out: list):
    if "all" in cond:
        for c in cond["all"]:
            facts_in(c, out)
    elif "any" in cond:
        for c in cond["any"]:
            facts_in(c, out)
    elif "not" in cond:
        facts_in(cond["not"], out)
    else:
        f = cond.get("fact")
        if isinstance(f, str) and is_known_fact(f) and f not in out:
            out.append(f)


# ---------------------------------------------------------------- session state
class Session:
    def __init__(self, config: dict):
        self.config = config
        self.balance = {}      # account -> booked balance (after debits/credits)
        self.reserved = {}     # account -> reserved by open holds
        for a in config["accounts"]:
            self.balance[a["account_id"]] = a["balance"]
            self.reserved[a["account_id"]] = 0
        self.frozen = set()
        self.fraud_payees = set()
        self.history = []      # processed events in seq order (with "_t")
        self.processed = {}    # seq -> (event, body)
        self.open_holds = {}   # seq -> (account, amount, internal_receiver or None)
        self.hold_count = {}   # (date, hour) -> count
        self.rules = []        # compiled, enabled, sorted
        self.default = {"decision": "APPROVE", "reason": "NONE"}
        self.gap_ms = config.get("gap_timeout_ms", 1500)

    def available(self, acct):
        return self.balance.get(acct, 0) - self.reserved.get(acct, 0)

    def set_ruleset(self, ruleset: dict, compiled: list):
        self.default = ruleset.get("default") or {"decision": "APPROVE", "reason": "NONE"}
        self.rules = compiled

    # ------------------------------------------------------------ processing
    def process(self, ev: dict) -> dict:
        ev = dict(ev)
        ev["_t"] = parse_ts(ev["ts"])
        typ = ev["type"]
        if typ in MONEY:
            body = self._money(ev)
        else:
            body = dict(ACK)
            body["reason_codes"] = ["NONE"]
            body["matched_rules"] = []
            body["actions"] = []
            if typ == "ANALYST_VERDICT":
                self._verdict(ev)
        self.history.append(ev)
        self.processed[ev["seq"]] = (ev, body)
        return body

    def _verdict(self, ev):
        ref = ev["ref_seq"]
        if type(ref) is not int or ref not in self.processed or ref >= ev["seq"]:
            return
        rev, rbody = self.processed[ref]
        if ev["verdict"] == "FRAUD" and rev["type"] == "TRANSFER":
            pa = get_path(rev, "counterparty.account_id")
            if pa is not None:
                self.fraud_payees.add(pa)
        hold = self.open_holds.pop(ref, None)
        if hold is None:
            return
        acct, amt, recv = hold
        self.reserved[acct] -= amt
        if ev["verdict"] == "LEGIT":
            self.balance[acct] -= amt
            if recv is not None and recv in self.balance:
                self.balance[recv] += amt

    def _money(self, ev) -> dict:
        typ, acct, amt = ev["type"], ev["account_id"], ev["amount"]
        if typ in MONEY_IN:
            self.balance[acct] += amt
            return {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                    "balance_after": self.available(acct),
                    "explanation": f"Money in: credited {amt} Taka to {acct}."}
        if acct in self.frozen:
            return {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"], "matched_rules": [],
                    "actions": [], "balance_after": self.available(acct),
                    "explanation": f"DECLINE: account {acct} is frozen."}
        if self.available(acct) < amt:
            return {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [],
                    "actions": [], "balance_after": self.available(acct),
                    "explanation": f"DECLINE: available balance {self.available(acct)} is lower than {amt}."}

        # step 4: rule engine
        t = ev["_t"]
        cache = {}

        def getfact(name):
            if name in cache:
                return cache[name]
            if name.startswith("event."):
                v = get_path(ev, name[6:])
            elif name in FEATURES:
                v = compute_feature(name, ev, t, self.history)
            elif name in BUILTINS:
                v = compute_builtin(name, ev, t, self)
            else:
                v = None
            if isinstance(v, (dict, list)):
                v = None if name.startswith("event.") and isinstance(v, (dict, list)) else v
            cache[name] = v
            return v

        fact_names = []
        for r in self.rules:
            facts_in(r["when"], fact_names)
        facts = {n: getfact(n) for n in fact_names}

        matched = []
        for r in self.rules:
            if eval_cond(r["when"], getfact):
                matched.append(r)
                if r["stop"]:
                    break
        if matched:
            decision = max((r["then"]["decision"] for r in matched), key=lambda d: RANK[d])
            reasons = []
            for r in matched:
                rc = r["then"]["reason"]
                if rc not in reasons:
                    reasons.append(rc)
            if len(reasons) > 1 and "NONE" in reasons:
                reasons.remove("NONE")
        else:
            decision = self.default.get("decision", "APPROVE")
            reasons = [self.default.get("reason", "NONE")]
        matched_ids = [r["id"] for r in matched]

        # step 5: hold capacity
        hour_key = (t.date().isoformat(), t.hour)
        if decision == "HOLD":
            cap = self.config.get("hold_capacity_per_hour", 0)
            if self.hold_count.get(hour_key, 0) >= cap:
                decision = "APPROVE"
                reasons = ["HOLD_CAPACITY_EXCEEDED"]
        # step 6: freeze
        actions = []
        if decision == "DECLINE" and any(r["then"]["decision"] == "DECLINE" and r["then"].get("freeze")
                                         for r in matched):
            actions = [{"type": "FREEZE", "account_id": acct}]
            self.frozen.add(acct)
        # step 7: apply
        recv = None
        if typ == "TRANSFER" and ev.get("rail") == "INTERNAL":
            recv = get_path(ev, "counterparty.account_id")
        if decision == "APPROVE":
            self.balance[acct] -= amt
            if recv is not None and recv in self.balance:
                self.balance[recv] += amt
        elif decision == "HOLD":
            self.reserved[acct] += amt
            self.open_holds[ev["seq"]] = (acct, amt, recv)
            self.hold_count[hour_key] = self.hold_count.get(hour_key, 0) + 1

        def fmt(v):
            if v is True:
                return "true"
            if v is False:
                return "false"
            if v is None:
                return "null"
            return str(v)

        by = (" by " + ", ".join(matched_ids)) if matched_ids else " by default"
        expl = f"{decision}{by} ({', '.join(reasons)})"
        if facts:
            expl += "; facts: " + ", ".join(f"{k}={fmt(v)}" for k, v in facts.items())
        expl += "."
        return {"decision": decision, "reason_codes": reasons, "matched_rules": matched_ids,
                "actions": actions, "balance_after": self.available(acct), "facts": facts,
                "explanation": expl}
