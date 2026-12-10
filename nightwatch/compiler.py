"""Deterministic compiler: spoken English rule text -> exact rule (Rule Language §1, §1.7, §2).

Pipeline per rule text:
  1. split the outcome (decision, reason, freeze, stop) from the condition;
  2. mask quoted strings, parentheses, event-kind lists and value lists so their inner
     "and"/"or"/"," are not taken as connectors;
  3. tokenize the condition into clauses and connectors (and/or/either/both/not/list heads)
     and parse them into all/any/not groups;
  4. turn each clause into one leaf: identify the keyword from the clause's meaning
     (measure, event kinds, key, window, filter, current-event inclusion), then op and value.
Anything that matches no keyword exactly compiles to an UNDEFINED fact, which reads as missing.
"""
from __future__ import annotations

import os
import re
import unicodedata

from .engine import FEATURES, OUT4

DECISIONS = {"approve": "APPROVE", "hold": "HOLD", "decline": "DECLINE"}
REASONS = [
    (r"account[\s-]+takeover", "ACCOUNT_TAKEOVER"),
    (r"mule\s+activity", "MULE_ACTIVITY"),
    (r"social[\s-]+engineering(\s+scam)?", "SOCIAL_ENGINEERING_SCAM"),
    (r"card[\s-]+testing", "CARD_TESTING"),
    (r"dormant[\s-]+reactivation", "DORMANT_REACTIVATION"),
    (r"no\s+fraud\s+reason", "NONE"),
]

# plain names of event types (singular, plural)
EVENT_NAMES = [
    (r"mfs\s+cash[\s-]*outs?", "MFS_CASHOUT"),
    (r"cash[\s-]*outs?", "MFS_CASHOUT"),
    (r"card\s+payments?", "CARD_TXN"),
    (r"card\s+transactions?", "CARD_TXN"),
    (r"bill\s+payments?", "BILL_PAY"),
    (r"bill\s+pays?", "BILL_PAY"),
    (r"password\s+resets?", "PASSWORD_RESET"),
    (r"device\s+changes?", "DEVICE_CHANGE"),
    (r"sim(?:\s+card)?\s+swaps?", "SIM_SWAP"),
    (r"beneficiary\s+adds?", "BENEFICIARY_ADD"),
    (r"salary\s+credits?", "SALARY_CREDIT"),
    (r"incoming\s+remittances?", "REMITTANCE_IN"),
    (r"analyst\s+verdicts?", "ANALYST_VERDICT"),
    (r"log[\s-]*ins?", "LOGIN"),
    (r"transfers?", "TRANSFER"),
]
EV_ALT = "|".join(f"(?:{p})" for p, _ in EVENT_NAMES)
EV_RUN = re.compile(rf"(?:\b(?:an?|the)\s+)?(?:{EV_ALT})(?:\s*(?:,\s*or|,\s*and|,|\bor\b|\band\b)\s*(?:an?\s+|the\s+)?(?:{EV_ALT}))+", re.I)

ENUM_WORDS = {
    "segment": [(r"students?", "STUDENT"), (r"salaried", "SALARIED"), (r"business", "BUSINESS"),
                (r"elderly", "ELDERLY"), (r"expat[\s_-]*famil(?:y|ies)", "EXPAT_FAMILY"),
                (r"general", "GENERAL")],
    "rail": [(r"npsb", "NPSB"), (r"beftn", "BEFTN"), (r"rtgs", "RTGS"), (r"internal", "INTERNAL")],
    "entry_mode": [(r"online", "ONLINE"), (r"point[\s-]+of[\s-]+sale|\bpos\b|in[\s-]+person|card[\s-]+present", "POS")],
    "verdict": [(r"fraud", "FRAUD"), (r"legit(?:imate)?", "LEGIT")],
}
NUMWORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6}


class CompileError(Exception):
    pass


# =============================================================== outcome
def split_outcome(text: str):
    t = " ".join(text.split())
    low = t.lower()
    stop = None
    if re.search(r"\b(?:don'?t|do\s+not|doesn'?t|never)\s+check\s+any\s+(?:further|more|other)\s+rules?", low) or \
            re.search(r"don.t\s+check\s+any\s+further", low):
        stop = True
    elif re.search(r"keep\s+checking\s+the\s+rest", low):
        stop = False
    freeze = bool(re.search(r"freeze\s+the\s+account", low))
    reason = None
    for p, code in REASONS:
        if re.search(r"\b" + p, low):
            reason = code
            break
    m = re.search(r"\b(approve|hold|decline)\b(?=\s+(?:it|this|the|that))", low) or \
        re.search(r"\b(approve|hold|decline)\b", low)
    if not m:
        raise CompileError("no decision")
    decision = DECISIONS[m.group(1)]
    if stop is None:
        stop = False
    # condition text
    start = m.start()
    before = t[:start]
    cond = None
    if re.match(r"^\s*(?:then\s+)?$", before, re.I) or not re.search(r"\b(if|when|whenever)\b", before, re.I):
        # outcome first: condition follows "when"/"if"
        rest = t[m.end():]
        mm = re.search(r"\b(?:when|if|whenever|in\s+case|where|should)\b", rest, re.I)
        if mm:
            cond = rest[mm.end():]
            # cut at the sentence end
            cond = re.split(r"(?<=[^0-9A-Z])\.\s+(?=[A-Z])|\.\s*$", cond, maxsplit=1)[0]
        else:
            cond = before
    else:
        mm = list(re.finditer(r"\b(?:if|when|whenever)\b", before, re.I))
        cond = before[mm[0].end():] if mm else before
    cond = strip_outcome_bits(cond)
    return cond, {"decision": decision, "reason": reason or "NONE", "freeze": freeze and decision == "DECLINE"}, stop


def strip_outcome_bits(c: str) -> str:
    c = re.sub(r",?\s*(?:and\s+)?(?:don'?t|do\s+not)\s+check\s+any\s+further\s+rules?", "", c, flags=re.I)
    c = re.sub(r",?\s*(?:and\s+)?keep\s+checking\s+the\s+rest", "", c, flags=re.I)
    c = re.sub(r",?\s*(?:and\s+)?freeze\s+the\s+account", "", c, flags=re.I)
    c = c.strip()
    c = re.sub(r"[\s,;:]*(?:then)?[\s,;:]*$", "", c, flags=re.I)
    c = re.sub(r"\.\s*$", "", c)
    c = re.sub(r"^\s*(?:,|then)\s*", "", c, flags=re.I)
    return c.strip()


# =============================================================== masking
class Masker:
    def __init__(self):
        self.quotes: list[str] = []
        self.blocks: dict[str, str] = {}

    def mask_quotes(self, s: str) -> str:
        def rep(m):
            self.quotes.append(m.group(1) if m.group(1) is not None else m.group(2))
            return f" QQ{len(self.quotes) - 1}QQ "
        return re.sub(r"\"([^\"]*)\"|“([^”]*)”", rep, s)

    def protect(self, s: str, pattern, flags=re.I) -> str:
        def rep(m):
            key = f"PP{len(self.blocks)}PP"
            self.blocks[key] = m.group(0)
            return f" {key} "
        return re.sub(pattern, rep, s, flags=flags)

    def unmask(self, s: str) -> str:
        for _ in range(4):
            for k, v in self.blocks.items():
                s = s.replace(k, v)
        return s


ATOM = r"(?:QQ\d+QQ|\d+\s*-\s*\d+|\d+\+|-?\d+|true|false|null|(?-i:[A-Z][A-Z0-9_+\-]*\b))"
LIST_RUN = rf"(?:the\s+(?:number|string)\s+)?{ATOM}(?:\s*(?:,\s*or|,\s*and|,|\bor\b|\band\b)\s*(?:the\s+(?:number|string)\s+)?{ATOM})*"


def premask(cond: str, mk: Masker) -> str:
    s = mk.mask_quotes(cond)
    s = " ".join(s.split())
    s = re.sub(r"\blogged\s+in\b(?!\s+(?:from|on|with)\s+\d)", "logins", s, flags=re.I)
    s = re.sub(r"\b(?:made|sent|did|done)\s+(?=(?:" + EV_ALT + r")\b)", "", s, flags=re.I)
    # phrases with inner "or" that are not connectors
    s = re.sub(r"\bor\s+more\b", "OR_MORE", s, flags=re.I)
    s = re.sub(r"\bor\s+less\b", "OR_LESS", s, flags=re.I)
    s = re.sub(r"\bmissing\s+or\s+null\b", "MISSING_OR_NULL", s, flags=re.I)
    s = re.sub(r"\btrue\s+or\s+false\b", "TRUE_OR_FALSE", s, flags=re.I)
    # parentheses
    s = mk.protect(s, r"\([^()]*\)")
    # runs of event kinds
    s = mk.protect(s, EV_RUN.pattern)
    # value lists after list operators
    s = mk.protect(s, rf"(?:contains\s+any\s+of\s+these(?:\s+words)?,?\s*(?:ignoring\s+case)?\s*:?\s*|\b(?:is\s+|are\s+)?(?:none|one)\s+of\s+(?:these|the\s+following)?\s*(?:values|words)?\s*:?\s*){LIST_RUN}")
    return s


# =============================================================== structure
CONNECT = re.compile(
    r"(?P<not>\bit\s+is\s+not\s+the\s+case\s+that\b|\bit'?s\s+not\s+the\s+case\s+that\b|\bit\s+isn'?t\s+the\s+case\s+that\b)"
    r"|(?P<emptyall>\ball\s+of\s+an\s+empty\s+list\s+of\s+conditions(?:[^.;]*?which\s+is\s+always\s+true|[^,;.]*))"
    r"|(?P<emptyany>\b(?:any|at\s+least)\s+(?:one\s+)?of\s+an\s+empty\s+list\s+of\s+conditions(?:[^.;]*?which\s+is\s+never\s+true|[^,;.]*))"
    r"|(?P<allof>\b(?:all\s+of\s+(?:these|the\s+following)(?:\s+conditions)?(?:\s+(?:are\s+met|hold|are\s+true|apply))?|(?:two|three|four|five|six|\d)\s+things(?:\s+(?:come\s+together|are\s+true|hold|all\s+hold|at\s+once|apply))?)\s*:)"
    r"|(?P<anyof>\b(?:any\s+(?:one\s+)?of\s+(?:these|the\s+following)(?:\s+conditions|\s+things)?(?:\s+(?:is\s+met|holds|is\s+true|applies))?|at\s+least\s+one\s+of\s+(?:these|the\s+following)(?:\s+conditions|\s+things)?(?:\s+(?:is\s+met|holds|is\s+true|applies))?|one\s+of\s+these\s+things(?:\s+(?:is\s+true|holds))?)\s*:)"
    r"|(?P<either>\beither\b)"
    r"|(?P<both>\bboth\b(?!\s+(?:of\s+)?(?:those|these|that|them)\b))"
    r"|(?P<ontop>,?\s*(?:and\s+)?(?:on\s+top\s+of\s+(?:both\s+of\s+)?(?:those|that|these|this|them)|in\s+addition|as\s+well\s+as|and\s+also|plus)\s*,?)"
    r"|(?P<and>,?\s*\band\b\s*,?)"
    r"|(?P<or>,?\s*\bor\b\s*,?)"
    r"|(?P<sep>[,;]|:)",
    re.I,
)


HAS_OP = re.compile(
    r"OR_MORE|OR_LESS|MISSING_OR_NULL|\bat\s+least\b|\bno\s+more\s+than\b|\bat\s+most\b|\b(?:more|less|fewer)\s+than\b"
    r"|\bis\b|\bwas\b|\bare\b|\bwere\b|\bequals?\b|\bcontains\b|\b(?:one|none)\s+of\b|\bit'?s\b|\bhas\b|\bhave\b"
    r"|\bmade\b|\bsent\b|\bswapped\b|\bfailed\b|\baged\b|\bpaid\b|\bconfirmed\b|PP\d+PP", re.I)
CONT_RE = re.compile(r"^\s*(?:including|not\s+counting|excluding|counting|in\s+the\b|during\b|is\b|was\b|are\b|equals\b|which\b|this\s+(?:one|event|payment|transfer|cash[\s-]*out|card\s+payment|bill\s+payment|transaction)\b|PP\d+PP\s*$)", re.I)


def tokenize(s: str):
    toks = []
    pos = 0
    for m in CONNECT.finditer(s):
        if m.start() > pos:
            chunk = s[pos:m.start()].strip()
            if chunk:
                toks.append(("C", chunk))
        kind = m.lastgroup
        if kind == "ontop":
            kind = "and"
        if kind == "allof":
            mm = re.match(r"\s*(two|three|four|five|six|\d)\s+things", m.group(0), re.I)
            toks.append(("allof", NUMWORDS.get(mm.group(1).lower()) if mm else None))
        elif kind == "emptyall":
            toks.append(("CONST", {"all": []}))
        elif kind == "emptyany":
            toks.append(("CONST", {"any": []}))
        else:
            toks.append((kind, None))
        pos = m.end()
    if pos < len(s) and s[pos:].strip():
        toks.append(("C", s[pos:].strip()))
    # merge consecutive separators: "and" after sep, etc.
    out = []
    for t in toks:
        if t[0] in ("and", "or", "sep") and out and out[-1][0] in ("and", "or", "sep"):
            prev = out[-1][0]
            if prev == "sep":
                out[-1] = t
            continue
        out.append(t)
    # re-join clause pieces split by a bare comma inside one condition
    merged = []
    for t in out:
        if t[0] == "C" and len(merged) >= 2 and merged[-1][0] == "sep" and merged[-2][0] == "C":
            left, right = merged[-2][1], t[1]
            if CONT_RE.match(right) or not HAS_OP.search(left) or not HAS_OP.search(right):
                merged.pop()
                merged[-1] = ("C", left + ", " + right)
                continue
        merged.append(t)
    out = merged
    # drop leading connectors
    while out and out[0][0] in ("and", "or", "sep"):
        out.pop(0)
    while out and out[-1][0] in ("and", "or", "sep"):
        out.pop()
    return out


class Parser:
    def __init__(self, toks, leaf_fn):
        self.t = toks
        self.i = 0
        self.leaf = leaf_fn

    def peek(self, k=0):
        j = self.i + k
        return self.t[j] if j < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def item(self):
        kind, val = self.peek()
        if kind is None:
            return {"all": []}
        if kind == "not":
            self.take()
            return {"not": self.item()}
        if kind == "CONST":
            self.take()
            return val
        if kind == "either":
            self.take()
            kids = [self.item()]
            while self.peek()[0] in ("or",) or (self.peek()[0] == "sep" and self._sep_then_or()):
                if self.peek()[0] == "sep":
                    self.take()
                    continue
                self.take()
                kids.append(self.item())
            return {"any": kids}
        if kind == "both":
            self.take()
            a = self.item()
            while self.peek()[0] == "sep":
                self.take()
            if self.peek()[0] == "and":
                self.take()
            b = self.item()
            return {"all": [a, b]}
        if kind in ("allof", "anyof"):
            self.take()
            n = val if kind == "allof" else None
            kids = [self.item()]
            stop_at = "or" if kind == "allof" else "and"
            while self.peek()[0] in ("and", "or", "sep") and (n is None or len(kids) < n):
                if n is None and self.peek()[0] == stop_at:
                    break
                if n is None and self.peek()[0] == "sep" and self.peek(1)[0] == stop_at:
                    break
                self.take()
                if self.peek()[0] in ("and", "or", "sep"):
                    self.take()
                if self.peek()[0] is None:
                    break
                kids.append(self.item())
            return {"all": kids} if kind == "allof" else {"any": kids}
        if kind == "C":
            self.take()
            return self.leaf(val)
        # stray connector
        self.take()
        return self.item()

    def _sep_then_or(self):
        return self.peek(1)[0] == "or"

    def top(self):
        kids = [self.item()]
        conns = []
        while self.peek()[0] is not None:
            k, _ = self.take()
            if k in ("and", "or", "sep"):
                conns.append(k)
                if self.peek()[0] is None:
                    break
                kids.append(self.item())
            else:
                self.i -= 1
                kids.append(self.item())
        if len(kids) == 1:
            return kids[0]
        if conns and all(c in ("or",) for c in conns if c != "sep") and "or" in conns and "and" not in conns:
            return {"any": kids}
        if "or" in conns and "and" in conns:
            # A and B or C is never said; fall back to and-groups split by or
            groups, cur = [], [kids[0]]
            for c, k in zip(conns, kids[1:]):
                if c == "or":
                    groups.append(cur)
                    cur = [k]
                else:
                    cur.append(k)
            groups.append(cur)
            return {"any": [g[0] if len(g) == 1 else {"all": g} for g in groups]}
        return {"all": kids}


# =============================================================== leaves
def event_types_in(s: str) -> set:
    found = set()
    low = s.lower()
    for p, code in EVENT_NAMES:
        for m in re.finditer(r"\b" + p + r"\b", low):
            found.add(code)
            low = low[:m.start()] + " " * (m.end() - m.start()) + low[m.end():]
    if re.search(r"\boutgoing\s+payments?\b", s, re.I) and not found:
        found |= set(OUT4)
    return found


class Leaf:
    def __init__(self, mk: Masker):
        self.mk = mk

    def q(self, s):
        m = re.fullmatch(r"\s*QQ(\d+)QQ\s*", s)
        return self.mk.quotes[int(m.group(1))] if m else None

    # ---- values
    def parse_atom(self, a: str, fact: str):
        a = a.strip().strip(",.;:")
        m = re.fullmatch(r"(?:the\s+string\s+)?QQ(\d+)QQ", a, re.I)
        if m:
            return self.mk.quotes[int(m.group(1))]
        m = re.fullmatch(r"(?:the\s+number\s+)?(-?\d+)(?:\s+(?:taka|minutes?|days?|percent|%))?", a, re.I)
        if m:
            if fact.endswith("age_band"):
                return a
            return int(m.group(1))
        if re.fullmatch(r"true", a, re.I):
            return True
        if re.fullmatch(r"false", a, re.I):
            return False
        if re.fullmatch(r"null", a, re.I):
            return None
        if fact.endswith("age_band"):
            m = re.fullmatch(r"(\d+)\s*(?:-|to)\s*(\d+)", a)
            if m:
                return f"{m.group(1)}-{m.group(2)}"
            if re.fullmatch(r"60\s*\+|60\s*OR_MORE", a, re.I):
                return "60+"
        e = enum_value(fact, a)
        if e is not None:
            return e
        return a.upper() if re.fullmatch(r"[A-Z][A-Z0-9_+\-]*", a) else a

    def parse_list(self, s: str, fact: str):
        s = s.strip()
        if re.search(r"\ban?\s+empty\s+list\b", s, re.I):
            return []
        parts = re.split(r"\s*(?:,\s*or|,\s*and|,|\bor\b|\band\b)\s*", s)
        return [self.parse_atom(p, fact) for p in parts if p.strip()]

    # ---- main
    def __call__(self, clause: str):
        raw = self.mk.unmask(clause)
        fact, rest = identify_fact(raw, self)
        return self.op_value(fact, raw, rest)

    def op_value(self, fact, raw, special):
        if special is not None:
            return special
        low = raw.lower()
        s = raw
        if re.search(r"MISSING_OR_NULL", s):
            return {"fact": fact, "op": "is_missing", "value": None}
        m = re.search(r"contains\s+any\s+of\s+these(?:\s+words)?,?\s*(?:ignoring\s+case)?\s*:?\s*(.*)$", s, re.I) or \
            re.search(r"contains\s+any\s+of\s*:?\s*(.*)$", s, re.I)
        if m:
            return {"fact": fact, "op": "contains_any", "value": [v for v in self.parse_list(m.group(1), fact) if True]}
        m = re.search(r"\bnone\s+of\s+(?:these|the\s+following)?\s*(?:values|words)?\s*:?\s*(.*)$", s, re.I)
        if m:
            return {"fact": fact, "op": "not_in", "value": self.parse_list(m.group(1), fact)}
        m = re.search(r"\bone\s+of\s+(?:these|the\s+following)?\s*(?:values|words)?\s*:?\s*(.*)$", s, re.I)
        if m:
            return {"fact": fact, "op": "in", "value": self.parse_list(m.group(1), fact)}
        if fact.endswith("age_band"):
            neg = bool(re.search(r"\b(?:not\s+equal\s+to|something\s+other\s+than|isn'?t|is\s+not)\b", low))
            m = re.search(r"(\d+\s*(?:-|to)\s*\d+|60\s*\+|60\s*OR_MORE)", s, re.I)
            val = self.parse_atom(m.group(1), fact) if m else None
            if m is None:
                mq = re.search(r"QQ\d+QQ", s)
                val = self.parse_atom(mq.group(0), fact) if mq else None
            return {"fact": fact, "op": "neq" if neg else "eq", "value": val}
        num = r"(?:the\s+number\s+)?(-?\d+)"
        for pat, op in ((rf"\bat\s+least\s+{num}", "gte"), (rf"{num}\s*(?:taka|minutes?|days?|percent|%|times|hours?)?\s*(?:\w+\s+){{0,3}}?OR_MORE", "gte"),
                        (rf"\bno\s+more\s+than\s+{num}", "lte"), (rf"\bat\s+most\s+{num}", "lte"),
                        (rf"{num}\s*(?:taka|minutes?|days?|percent|%|times|hours?)?\s*(?:\w+\s+){{0,3}}?OR_LESS", "lte"),
                        (rf"\b(?:more|greater|higher|larger|bigger)\s+than\s+{num}", "gt"),
                        (rf"\b(?:less|fewer|lower|smaller)\s+than\s+{num}", "lt")):
            m = re.search(pat, s, re.I)
            if m:
                return {"fact": fact, "op": op, "value": int(m.group(1))}
        neg = bool(re.search(r"\b(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than|something\s+other\s+than|not\s+equal\s+to|does\s+not\s+equal|doesn'?t\s+equal)\b", low))
        op = "neq" if neg else "eq"
        # explicit value
        m = re.search(r"\b(?:equal\s+to|equals|other\s+than|is|was|are|be)\s+(the\s+(?:number|string)\s+)?(QQ\d+QQ|-?\d+|true|false|null)\b", s, re.I)
        if not m:
            m = re.search(r"(the\s+(?:number|string)\s+)?(QQ\d+QQ|true|false)\b", s, re.I)
        if m:
            atom = (m.group(1) or "") + m.group(2)
            return {"fact": fact, "op": op, "value": self.parse_atom(atom, fact)}
        m = re.search(r"(?<![\w.])(-?\d+)(?![\w.])", s)
        if m and not fact.startswith("event.type"):
            return {"fact": fact, "op": op, "value": int(m.group(1))}
        # enum plain words
        key = fact.split(".")[-1]
        if key in ENUM_WORDS:
            v = enum_value(fact, s)
            if v is not None:
                return {"fact": fact, "op": op, "value": v}
        return {"fact": fact, "op": op, "value": True}


def enum_value(fact: str, s: str):
    key = fact.split(".")[-1]
    if key in ENUM_WORDS:
        for p, code in ENUM_WORDS[key]:
            if re.search(r"(?<![a-z])(?:" + p + r")(?![a-z])", s, re.I):
                return code
    if fact == "event.type":
        t = event_types_in(s)
        if len(t) == 1:
            return t.pop()
    return None


# =============================================================== fact identification
WINDOW_RE = re.compile(
    r"\b(?:in|during|over|within|across)\s+the\s+(?:last\s+|past\s+|previous\s+|preceding\s+)?(\d+)\s+minutes?\b"
    r"|\bthe\s+(\d+)\s+minutes?\s+(?:before|leading|prior)\b"
    r"|\b(?:in|over)\s+the\s+(?:last|past)\s+(\d+)\s+min", re.I)
INC_POS = re.compile(r"\b(?:includ(?:ing|ed|es)\s+this|this\s+(?:one|event|payment|transfer|cash[\s-]*out|transaction)\s+(?:included|too|itself|counts|counted|as\s+well)|count(?:ing|s)?\s+this\s+(?:one|event|payment|transfer|cash[\s-]*out)|(?:together|along)\s+with\s+this|also\s+counts?|as\s+well\s+as\s+this|plus\s+this)", re.I)
INC_NEG = re.compile(r"\b(?:not\s+counting|excluding|without\s+counting|leaving\s+out|does\s+not\s+count|doesn'?t\s+count|not\s+including)\b", re.I)


def detect_keys(s: str) -> set:
    low = s.lower()
    keys = set()
    if re.search(r"\bcard\b(?!\s+payments?|\s+transactions?|\s+testing)", low):
        keys.add("card")
    if re.search(r"\bdevices?\b(?!\s+changes?)", low) and not re.search(r"different\s+devices", low):
        keys.add("device")
    if re.search(r"\b(payee|recipient|receiving\s+account|beneficiar|counterpart)", low):
        keys.add("payee")
    if re.search(r"\b(customer|they|their|them|he|she|his|her|person)\b", low):
        keys.add("customer")
    if re.search(r"\baccount\b", low):
        keys.add("account")
    return keys


PRIMARY_RE = re.compile(
    r"\b(?:same|this|that|their|his|her|the\s+customer'?s|this\s+customer'?s)\s+"
    r"(payee(?:'s)?\s+account|receiving\s+account|payee|recipient|card|device|account|customer)\b", re.I)


def primary_keys(s: str) -> set:
    """The keys a clause names explicitly ("the same card", "this payee", "their device")."""
    out = set()
    for m in PRIMARY_RE.finditer(s):
        w = m.group(1).lower()
        out.add("payee" if w.startswith(("payee", "recipient", "receiving")) else w)
    return out


def identify_fact(s: str, leaf: Leaf):
    """Return (fact keyword, special leaf or None)."""
    low = s.lower()
    types = event_types_in(s)
    wm = WINDOW_RE.search(s)
    window = int(next(g for g in wm.groups() if g)) if wm else None
    s_nowin = WINDOW_RE.sub(" ", s) if wm else s

    def undefined(tag):
        return "UNDEFINED:" + tag

    # ---------- features with a window
    if window is not None:
        kind = "count"
        if re.search(r"\b(different|distinct|unique|separate)\b", low):
            if re.search(r"\bagents?\b", low):
                kind = "distinct:agent_id"
            elif re.search(r"\bdevices?\b", low) and re.search(r"different\s+devices|distinct\s+devices|unique\s+devices|separate\s+devices", low):
                kind = "distinct:device_id"
            elif re.search(r"different\s+(?:customers?|people|persons?|users?)|distinct\s+(?:customers?|people)|unique\s+(?:customers?|people)", low):
                kind = "distinct:customer.id"
            else:
                kind = "distinct:account_id"
        elif re.search(r"\b(largest|biggest|highest|maximum|max|single\s+largest|most\s+expensive)\b", low):
            kind = "max"
        elif re.search(r"\b(total|sum|added\s+up|add\s+up|adds\s+up|combined|altogether|in\s+all|summed)\b", low):
            kind = "sum"
        if kind == "distinct:agent_id" and not types:
            types = {"MFS_CASHOUT"}
        if kind in ("distinct:account_id",) and not types:
            types = {"TRANSFER"}
        filt = None
        if "LOGIN" in types and re.search(r"\b(fail|failed|failing|unsuccessful|wrong)\b|failed\s+to\s+log", low):
            filt = "failed"
        if re.search(r"failed\s+to\s+log\s*in|failed\s+log[\s-]*ins?|unsuccessful\s+log", low):
            types = {"LOGIN"} if not types or types == {"LOGIN"} else types
            filt = "failed"
        special_strip = s_nowin
        if re.search(r"(?:of|worth|for)\s+(?:at\s+least\s+10000|10000\s*(?:taka\s*)?OR_MORE)|(?:at\s+least\s+10000|10000\s*(?:taka\s*)?OR_MORE)\s*(?:taka)?\s*(?:each|or\s+more\s+each)?", s, re.I) and \
                len(re.findall(r"\bat\s+least\s+-?\d+|-?\d+\s*(?:\w+\s+){0,3}?OR_MORE|\bno\s+more\s+than|OR_LESS|more\s+than|less\s+than|fewer\s+than", s, re.I)) >= 2:
            filt = "big"
            special_strip = re.sub(r"(?:of|worth|for)?\s*(?:at\s+least\s+10000|10000\s*(?:taka\s*)?OR_MORE)\s*(?:taka)?", " ", s_nowin, count=1, flags=re.I)
        elif "CARD_TXN" in types and re.search(r"(?:of|worth|for)?\s*(?:at\s+most\s+100|no\s+more\s+than\s+100|100\s*(?:taka\s*)?OR_LESS)\b", s, re.I) and \
                len(re.findall(r"\bat\s+least\s+-?\d+|OR_MORE|\bno\s+more\s+than|\bat\s+most|OR_LESS|more\s+than|less\s+than|fewer\s+than", s, re.I)) >= 2:
            filt = "small"
            special_strip = re.sub(r"(?:of|worth|for)?\s*(?:at\s+most\s+100|no\s+more\s+than\s+100|100\s*(?:taka\s*)?OR_LESS)\s*(?:taka)?\b", " ", s_nowin, count=1, flags=re.I)
        if "TRANSFER" in types and kind == "sum" and re.search(r"never\s+(?:been\s+)?paid|new\s+payees?|first[\s-]+time|not\s+paid\s+before|no\s+first", low):
            filt = "newpayee"
        inc = bool(INC_POS.search(s)) and not INC_NEG.search(s)
        explicit_neg = bool(INC_NEG.search(s))
        cands = [n for n, sp in FEATURES.items()
                 if sp["kind"] == kind and sp["types"] == frozenset(types) and sp["window"] == window
                 and sp["filt"] == filt]
        keys = detect_keys(re.sub(EV_RUN.pattern, " ", s, flags=re.I))
        prims = primary_keys(s)

        def key_ok(name):
            k = FEATURES[name]["key"]
            if not prims:
                return True
            # each customer owns exactly one account, so these two keys select the same events
            return k in prims or (k in ("account", "customer") and bool(prims & {"account", "customer"}))

        cands = [n for n in cands if key_ok(n)]
        if len(cands) > 1:
            byk = [n for n in cands if FEATURES[n]["key"] in (prims or keys)]
            if byk:
                cands = byk
        if len(cands) > 1:
            pick = [n for n in cands if FEATURES[n]["inc"] == inc]
            cands = pick or cands
        if len(cands) == 1:
            name = cands[0]
            sp = FEATURES[name]
            if sp["inc"] and explicit_neg:
                return undefined("inc"), None
            return name, leaf.op_value(name, special_strip, None)
        return undefined(f"{kind}-{window}"), None

    # ---------- minutes since
    if re.search(r"\bminutes?\b", low) and re.search(r"\b(ago|since|passed|elapsed|gone\s+by|went\s+by|before\s+this)\b", low):
        name = None
        if "SIM_SWAP" in types:
            name = "f.mins_since_sim_swap"
        elif "PASSWORD_RESET" in types or re.search(r"password\s+was\s+reset|reset\s+(?:their|the)\s+password", low):
            name = "f.mins_since_reset"
        elif "DEVICE_CHANGE" in types or re.search(r"changed\s+(?:their|the)\s+device|moved\s+.*\s+to\s+a\s+new\s+device", low):
            name = "f.mins_since_device_change"
        elif re.search(r"beneficiar|saved\s+(?:this|the)\s+payee|added\s+(?:this|the)\s+payee|payee\s+was\s+(?:added|saved)", low):
            name = "counterparty.mins_since_beneficiary_add"
        elif "LOGIN" in types or re.search(r"log(?:ged)?\s*in", low):
            if re.search(r"fail|unsuccessful", low):
                name = "f.mins_since_fail"
            elif re.search(r"success|worked|succeeded", low):
                name = "f.mins_since_login"
        elif types == set(OUT4) or re.search(r"outgoing", low):
            name = "f.mins_since_out"
        elif re.search(r"sim\b", low) and re.search(r"swap", low):
            name = "f.mins_since_sim_swap"
        if name:
            return name, leaf.op_value(name, s, None)

    # ---------- latest-value features
    latest = bool(re.search(r"\b(latest|last|previous|most\s+recent|prior|earlier)\b", low))
    if re.search(r"\bmemo\b|\bnote\b", low):
        if latest:
            name = "f.last_out_memo" if "MFS_CASHOUT" in types else "f.last_memo"
            return name, leaf.op_value(name, s, None)
        return "event.memo", None
    if re.search(r"\bmethod\b|reset\s+(?:by|through|via|using)|password\s+was\s+reset\s+(?:by|through|via)|(?:done|made|carried\s+out|happened)\s+(?:by|through|via)\s+QQ", s, re.I):
        if latest:
            return "f.last_reset_method", None
        return "event.method", None
    if re.search(r"new\s+device", low) and re.search(r"device\s+change|changed|moved", low) and latest:
        return "f.new_device", None

    # ---------- built-ins
    if re.search(r"\bbalance\b|could\s+still\s+spend|available\s+to\s+spend|can\s+still\s+spend", low):
        return "account.balance", None
    if re.search(r"percent|%|per\s+cent", low):
        return "txn.amount_pct_of_monthly_avg", None
    if re.search(r"\bhour\b", low):
        return "txn.hour", None
    if re.search(r"confirmed", low) and re.search(r"fraud", low):
        sp = None
        neg = re.search(r"\bnot\b|\bhasn'?t\b|\bhave\s+not\b|\bnever\b", low)
        if not re.search(r"\b(true|false|the\s+number|the\s+string|QQ\d+QQ)\b", s, re.I):
            sp = {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": not neg}
        return "counterparty.confirmed_fraud", sp
    if re.search(r"first\s+paid|first\s+sent|first\s+seen", low) and re.search(r"\bdays?\b", low):
        return "counterparty.first_seen_days", None
    if re.search(r"never\s+(?:been\s+)?paid|new\s+payee|payee\s+is\s+new|first[\s-]+time\s+payee|not\s+paid\s+before|paid\s+before|whether\s+the\s+payee\s+is\s+new", low):
        sp = None
        if not re.search(r"\b(true|false|the\s+number|the\s+string)\b|QQ\d+QQ", s, re.I):
            neg = bool(re.search(r"\b(already|has\s+paid|have\s+paid|had\s+paid|previously\s+paid)\b", low)) and not re.search(r"never", low)
            sp = {"fact": "counterparty.is_new", "op": "eq", "value": not neg}
        return "counterparty.is_new", sp
    if re.search(r"\b(home|usual)\s+(?:city|district|place|geo|area|town|location)|home\s+geo|at\s+home|from\s+home|away\s+from\s+home", low):
        if re.search(r"QQ\d+QQ", s) and not re.search(r"\b(true|false)\b", low):
            return "event.customer.home_geo", None
        sp = None
        if not re.search(r"\b(true|false|the\s+number|the\s+string)\b", low):
            neg = bool(re.search(r"\b(not|away|outside|other\s+than|isn'?t|differ|different)\b", low))
            sp = {"fact": "txn.geo_is_home", "op": "eq", "value": not neg}
        return "txn.geo_is_home", sp

    # ---------- event fields
    if re.search(r"\bpercent", low):
        return "txn.amount_pct_of_monthly_avg", None
    if re.search(r"average\s+monthly|monthly\s+average|avg_monthly", low):
        return "event.customer.avg_monthly_out", None
    if re.search(r"\b(aged|age\s+band|age\s+group|years\s+old|age\s+is)\b", low):
        return "event.customer.age_band", None
    if re.search(r"account\s+(?:was\s+)?opened|account\s+age|account\s+is\s+\S+\s+days\s+old|opened\s+\S+\s+days|days\s+since\s+(?:the\s+)?(?:customer'?s\s+)?account\s+was\s+opened|days\s+old", low):
        return "event.customer.account_age_days", None
    if re.search(r"last\s+active|inactive|last\s+activity|dormant\s+for|days\s+since\s+(?:the\s+customer\s+was\s+)?last", low):
        return "event.customer.last_active_days", None
    if re.search(r"\bsegment\b", low) or enum_value("event.customer.segment", low) is not None and re.search(r"\bcustomers?\b|\bsegment|\bis\s+an?\s+(?:student|elderly|salaried|business)", low):
        return "event.customer.segment", None
    if re.search(r"\brail\b|sent\s+(?:by|over|via|through)\s+(?:npsb|beftn|rtgs|internal)|\b(npsb|beftn|rtgs)\b|internal\s+transfer|(?:by|over|via)\s+internal", low):
        return "event.rail", None
    if re.search(r"entry\s+mode|\bonline\b|point\s+of\s+sale|\bpos\b|in\s+person", low) and not re.search(r"merchant", low):
        return "event.entry_mode", None
    if re.search(r"merchant", low):
        if re.search(r"categor|sells|kind|type", low):
            return "event.merchant.category", None
        if re.search(r"countr|based|located", low):
            return "event.merchant.country", None
        return "event.merchant.id", None
    if re.search(r"biller|kind\s+of\s+bill|bill\s+categor|bill\s+is\s+for|type\s+of\s+bill", low):
        return "event.biller_category", None
    if re.search(r"\bagent\b", low):
        return "event.agent_id", None
    if re.search(r"source\s+country|remittance\s+came\s+from|sent\s+from|came\s+from|country\s+the\s+remittance", low):
        return "event.source_country", None
    if re.search(r"salary\s+(?:was\s+)?paid\s+by|paid\s+the\s+salary|\bsource\b|employer", low):
        return "event.source", None
    if re.search(r"\bverdict\b", low):
        return "event.verdict", None
    if re.search(r"ref(?:erenced)?\s+seq|earlier\s+event\s+the\s+verdict|which\s+event", low):
        return "event.ref_seq", None
    if re.search(r"old\s+device|previous\s+device|device\s+before", low):
        return "event.old_device_id", None
    if re.search(r"new\s+device|device\s+after", low):
        return "event.new_device_id", None
    if re.search(r"beneficiar|saved\s+payee|added\s+payee", low):
        if re.search(r"\bbank\b", low):
            return "event.beneficiary.bank", None
        if re.search(r"\bname\b", low):
            return "event.beneficiary.name", None
        return "event.beneficiary.account_id", None
    if re.search(r"payee|recipient|counterpart|receiving", low):
        if re.search(r"\bbank\b", low):
            return "event.counterparty.bank", None
        if re.search(r"\bname\b|named|called", low):
            return "event.counterparty.name", None
        if re.search(r"first[\s_]seen", low):
            return "event.counterparty.first_seen", None
        return "event.counterparty.account_id", None
    if re.search(r"log(?:in|\s+in)\s+(?:worked|succeeded|was\s+successful|failed)|\bsucce|\bsuccess", low):
        sp = None
        if not re.search(r"\b(true|false|the\s+number|the\s+string)\b", low):
            neg = bool(re.search(r"fail|not|unsuccessful|didn'?t", low))
            sp = {"fact": "event.success", "op": "eq", "value": not neg}
        return "event.success", sp
    if re.search(r"\bcard\b", low) and re.search(r"\bcard\s+(?:used|id|is|was)|\bthe\s+card\b", low):
        return "event.card_id", None
    if re.search(r"\bdevice\b", low):
        return "event.device_id", None
    if re.search(r"\bamount\b|\btaka\b|\bsum\s+of\s+the\s+payment", low):
        return "event.amount", None
    if re.search(r"\b(geo|city|district|place|location|made\s+(?:in|from)|town)\b", low):
        return "event.geo", None
    if re.search(r"\bcustomer\s+(?:id|is)\b|\bthe\s+customer\b.*QQ", low):
        return "event.customer.id", None
    if re.search(r"\baccount\b", low) and re.search(r"QQ\d+QQ", s):
        return "event.account_id", None
    # event type
    if types or re.search(r"event\s+type|type\s+of\s+(?:the\s+)?event|kind\s+of\s+event", low):
        lst = sorted(types, key=lambda x: [c for _, c in EVENT_NAMES].index(x))
        # keep the order the text names them in
        order = []
        for m in re.finditer(EV_ALT, low):
            for p, code in EVENT_NAMES:
                if re.fullmatch(p, m.group(0)) and code not in order:
                    order.append(code)
                    break
        lst = order or lst
        neg = bool(re.search(r"\bnot\b|\bisn'?t\b|other\s+than|none\s+of", low))
        if re.search(r"\b(?:one|none)\s+of\b", low) or len(lst) > 1:
            return "event.type", {"fact": "event.type", "op": "not_in" if neg else "in", "value": lst}
        if lst:
            return "event.type", {"fact": "event.type", "op": "neq" if neg else "eq", "value": lst[0]}
    return undefined("unknown"), None


# =============================================================== public API
def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    for a, b in (("\u2019", "'"), ("\u2018", "'"), ("\u201c", '"'), ("\u201d", '"'), ("\u2013", "-"),
                 ("\u2014", "-"), ("\u00a0", " ")):
        text = text.replace(a, b)
    return text


def compile_rule(text: str):
    cond_text, then, stop = split_outcome(normalize_text(text))
    mk = Masker()
    masked = premask(cond_text, mk)
    # strip leading filler like "the following holds:" without a group
    toks = tokenize(masked)
    if not toks:
        when = {"all": []}
    else:
        when = Parser(toks, Leaf(mk)).top()
    return {"when": when, "then": then, "stop": stop}


_CACHE: dict[str, dict] = {}


def compile_ruleset(ruleset: dict):
    """Returns (compiled enabled rules sorted by priority/id, ok)."""
    out = []
    ok = True
    for r in ruleset.get("rules", []):
        if not r.get("enabled"):
            continue
        text = r["text"]
        try:
            if text not in _CACHE:
                _CACHE[text] = compile_rule(text)
            c = _CACHE[text]
        except Exception as exc:
            print(f"compile failed for {r.get('id')}: {exc!r}", flush=True)
            ok = False
            continue
        out.append({"id": r["id"], "priority": r["priority"], **c})
    out.sort(key=lambda x: (x["priority"], x["id"]))
    if not ok and os.environ.get("NW_STRICT_422") == "1":
        return out, False
    return out, True
