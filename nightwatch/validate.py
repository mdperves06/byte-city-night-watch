"""Request validation (Problem Statement §7, §8.4). Returns an error code or None."""
from __future__ import annotations

import re
from datetime import datetime, date

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

CUSTOMER = ["id", "segment", "age_band", "account_age_days", "last_active_days", "avg_monthly_out", "home_geo"]

TYPE_FIELDS = {
    "ANALYST_VERDICT": ["ref_seq", "verdict"],
    "BENEFICIARY_ADD": ["customer", "beneficiary"],
    "BILL_PAY": ["customer", "account_id", "amount", "biller_category"],
    "CARD_TXN": ["customer", "account_id", "amount", "card_id", "merchant", "entry_mode"],
    "DEVICE_CHANGE": ["customer", "old_device_id", "new_device_id"],
    "LOGIN": ["customer", "device_id", "geo", "success"],
    "MFS_CASHOUT": ["customer", "account_id", "amount", "agent_id", "geo"],
    "PASSWORD_RESET": ["customer", "device_id", "method"],
    "REMITTANCE_IN": ["customer", "account_id", "amount", "source_country"],
    "RULES_UPDATE": ["rules"],
    "SALARY_CREDIT": ["customer", "account_id", "amount", "source"],
    "SESSION_END": [],
    "SESSION_START": ["config"],
    "SIM_SWAP": ["customer"],
    "TRANSFER": ["customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"],
}
SUB = {
    "customer": CUSTOMER,
    "counterparty": ["account_id", "bank", "name"],
    "beneficiary": ["account_id", "bank", "name"],
    "merchant": ["id", "category", "country"],
    "config": ["night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules"],
    "rules": ["version", "default", "rules"],
}
ENUMS = {
    "rail": {"NPSB", "BEFTN", "RTGS", "INTERNAL"},
    "entry_mode": {"ONLINE", "POS"},
    "verdict": {"FRAUD", "LEGIT"},
    "segment": {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"},
    "age_band": {"18-25", "26-35", "36-45", "46-59", "60+"},
}
STR_FIELDS = {"account_id", "card_id", "agent_id", "device_id", "geo", "biller_category", "source",
              "source_country", "old_device_id", "new_device_id", "method"}


def is_int(x):
    return type(x) is int


def valid_ts(s):
    if type(s) is not str or not TS_RE.match(s):
        return False
    try:
        datetime.fromisoformat(s)
        return True
    except ValueError:
        return False


def valid_date(s):
    if type(s) is not str or not DATE_RE.match(s):
        return False
    try:
        date.fromisoformat(s)
        return True
    except ValueError:
        return False


def _missing(obj: dict, fields) -> bool:
    return any(obj.get(f) is None for f in fields)


def check_missing(ev: dict):
    for f in ("session_id", "seq", "type", "ts", "received_at"):
        if ev.get(f) is None:
            return "MISSING_FIELD"
    typ = ev["type"]
    if type(typ) is not str or typ not in TYPE_FIELDS:
        return "UNKNOWN_TYPE"
    fields = TYPE_FIELDS[typ]
    if _missing(ev, fields):
        return "MISSING_FIELD"
    for f in fields:
        if f in SUB and isinstance(ev[f], dict):
            if _missing(ev[f], SUB[f]):
                return "MISSING_FIELD"
    if typ == "TRANSFER" and isinstance(ev["counterparty"], dict) and "first_seen" not in ev["counterparty"]:
        return "MISSING_FIELD"
    if typ == "SESSION_START" and isinstance(ev["config"], dict):
        rs = ev["config"]["rules"]
        if isinstance(rs, dict) and _missing(rs, SUB["rules"]):
            return "MISSING_FIELD"
        accts = ev["config"]["accounts"]
        if isinstance(accts, list):
            for a in accts:
                if isinstance(a, dict) and _missing(a, ["account_id", "customer_id", "balance"]):
                    return "MISSING_FIELD"
    return None


def _check_ruleset(rs) -> bool:
    if not isinstance(rs, dict) or not isinstance(rs.get("rules"), list) or not isinstance(rs.get("default"), dict):
        return False
    d = rs["default"]
    if d.get("decision") not in ("APPROVE", "HOLD", "DECLINE") or type(d.get("reason")) is not str:
        return False
    for r in rs["rules"]:
        if not isinstance(r, dict):
            return False
        if type(r.get("id")) is not str or not is_int(r.get("priority")) or type(r.get("enabled")) is not bool \
                or type(r.get("text")) is not str:
            return False
    return True


def check_invalid(ev: dict):
    if type(ev["session_id"]) is not str:
        return "INVALID_FIELD"
    if not is_int(ev["seq"]) or ev["seq"] < 1:
        return "INVALID_FIELD"
    if not valid_ts(ev["ts"]) or not valid_ts(ev["received_at"]):
        return "INVALID_FIELD"
    if datetime.fromisoformat(ev["received_at"]) < datetime.fromisoformat(ev["ts"]):
        return "INVALID_FIELD"  # received_at is never earlier than ts (§7.2)
    typ = ev["type"]
    if typ == "SESSION_START" and ev["seq"] != 1:
        return "INVALID_FIELD"
    for f in TYPE_FIELDS[typ]:
        v = ev[f]
        if f in SUB and not isinstance(v, dict):
            return "INVALID_FIELD"
        if f in STR_FIELDS and type(v) is not str:
            return "INVALID_FIELD"
        if f in ENUMS and v not in ENUMS[f]:
            return "INVALID_FIELD"
    if "amount" in TYPE_FIELDS[typ]:
        if not is_int(ev["amount"]) or ev["amount"] <= 0:
            return "INVALID_FIELD"
    if "customer" in TYPE_FIELDS[typ]:
        c = ev["customer"]
        if type(c["id"]) is not str or type(c["home_geo"]) is not str:
            return "INVALID_FIELD"
        if c["segment"] not in ENUMS["segment"] or c["age_band"] not in ENUMS["age_band"]:
            return "INVALID_FIELD"
        for k in ("account_age_days", "last_active_days", "avg_monthly_out"):
            if not is_int(c[k]) or c[k] < 0:
                return "INVALID_FIELD"
    if typ == "LOGIN" and type(ev["success"]) is not bool:
        return "INVALID_FIELD"
    if typ == "ANALYST_VERDICT" and (not is_int(ev["ref_seq"]) or ev["ref_seq"] < 1):
        return "INVALID_FIELD"
    if typ == "TRANSFER":
        cp = ev["counterparty"]
        for k in ("account_id", "bank", "name"):
            if type(cp[k]) is not str:
                return "INVALID_FIELD"
        if cp["first_seen"] is not None and not valid_date(cp["first_seen"]):
            return "INVALID_FIELD"
    if typ in ("TRANSFER", "MFS_CASHOUT") and ev.get("memo") is not None and type(ev["memo"]) is not str:
        return "INVALID_FIELD"
    if typ == "BENEFICIARY_ADD":
        b = ev["beneficiary"]
        if any(type(b[k]) is not str for k in ("account_id", "bank", "name")):
            return "INVALID_FIELD"
    if typ == "CARD_TXN":
        m = ev["merchant"]
        if any(type(m[k]) is not str for k in ("id", "category", "country")):
            return "INVALID_FIELD"
    if typ == "SESSION_START":
        cfg = ev["config"]
        if not valid_ts(cfg["night_start"]) or not valid_ts(cfg["night_end"]):
            return "INVALID_FIELD"
        if not is_int(cfg["hold_capacity_per_hour"]) or cfg["hold_capacity_per_hour"] < 0:
            return "INVALID_FIELD"
        if not is_int(cfg["gap_timeout_ms"]) or cfg["gap_timeout_ms"] < 0:
            return "INVALID_FIELD"
        if not isinstance(cfg["accounts"], list):
            return "INVALID_FIELD"
        for a in cfg["accounts"]:
            if not isinstance(a, dict) or type(a["account_id"]) is not str or type(a["customer_id"]) is not str \
                    or not is_int(a["balance"]):
                return "INVALID_FIELD"
        if not _check_ruleset(cfg["rules"]):
            return "INVALID_FIELD"
    if typ == "RULES_UPDATE" and not _check_ruleset(ev["rules"]):
        return "INVALID_FIELD"
    return None
