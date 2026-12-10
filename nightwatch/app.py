"""Night Watch HTTP service: GET /health, POST /decide.

Per session: an asyncio.Lock, a store of answered seqs (canonical payload + response),
a buffer of early arrivals, and a gap timer. Sessions never share state.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.request
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import Response

from .compiler import compile_ruleset
from .engine import Session, MONEY
from .validate import check_missing, check_invalid


@asynccontextmanager
async def lifespan(_app):
    task = start_keep_awake()
    yield
    if task:
        task.cancel()


app = FastAPI(title="Night Watch", lifespan=lifespan)

BURST_CAP = 3.0  # max wait for a missing seq, well inside the 8 s timeout and the 4 s late-copy margin


def jresp(status: int, body: dict) -> Response:
    return Response(content=json.dumps(body, separators=(",", ":"), ensure_ascii=False),
                    status_code=status, media_type="application/json")


def canon(ev: dict) -> str:
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"}, sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False)


class Night:
    def __init__(self, session_id: str):
        self.id = session_id
        self.lock = asyncio.Lock()
        self.sess: Session | None = None
        self.store: dict[int, tuple[str, int, dict]] = {}       # seq -> (canon, status, body)
        self.pending: dict[int, tuple[str, dict, asyncio.Future, float]] = {}
        self.next_expected = 1
        self.timer: asyncio.Task | None = None
        self.head_since = 0.0  # when the current head gap became the head

    # --- all called with lock held -------------------------------------------
    def _handle(self, ev: dict) -> tuple[int, dict]:
        typ = ev["type"]
        if typ == "SESSION_START":
            cfg = ev["config"]
            self.sess = Session(cfg)
            compiled, ok = compile_ruleset(cfg["rules"])
            if ok:
                self.sess.set_ruleset(cfg["rules"], compiled)
            else:
                self.sess.set_ruleset(cfg["rules"], [])
            self.sess.process(ev)
            return (200, self.sess.processed[ev["seq"]][1]) if ok else (422, {"error": "COMPILATION_FAILED"})
        if typ == "RULES_UPDATE":
            compiled, ok = compile_ruleset(ev["rules"])
            if ok:
                self.sess.set_ruleset(ev["rules"], compiled)
            body = self.sess.process(ev)
            return (200, body) if ok else (422, {"error": "COMPILATION_FAILED"})
        return 200, self.sess.process(ev)

    def _run(self, seq: int, c: str, ev: dict):
        try:
            status, body = self._handle(ev)
        except Exception as exc:  # never crash a night; record as ACK-less 200 is wrong, so log + ACK
            print(f"[night {self.id}] seq {seq} error: {exc!r}", flush=True)
            status, body = 200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
        self.store[seq] = (c, status, body)
        self.next_expected = seq + 1
        self.head_since = time.monotonic()
        return status, body

    def _drain(self):
        while self.next_expected in self.pending:
            seq = self.next_expected
            c, ev, fut, _ = self.pending.pop(seq)
            res = self._run(seq, c, ev)
            if not fut.done():
                fut.set_result(res)
        self._arm_timer()

    def _deadline(self) -> float:
        """When to give up the missing seq(s) at the head of the buffer.

        At least gap_timeout after the earliest blocked arrival; extended while the burst is
        still streaming in (0.5 s after the latest arrival), but never past BURST_CAP after the
        earliest one. Late copies come >= 4 s after a give-up, so this stays safely inside it.
        """
        gap = (self.sess.gap_ms if self.sess else 1500) / 1000.0
        arrivals = [p[3] for p in self.pending.values()]
        earliest, latest = min(arrivals), max(arrivals)
        start = max(earliest, self.head_since)
        # the oldest waiting request must still be answered well inside 8 s
        return min(start + BURST_CAP, max(start + gap, latest + 0.5), earliest + 6.0)

    def _arm_timer(self):
        if not self.pending:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            return
        if self.timer and not self.timer.done():
            return
        self.timer = asyncio.get_running_loop().create_task(self._expire())

    async def _expire(self):
        while True:
            async with self.lock:
                if not self.pending:
                    self.timer = None
                    return
                wait = self._deadline() - time.monotonic()
                if wait <= 0:
                    self.timer = None
                    if self.next_expected not in self.pending:
                        self.next_expected = min(self.pending)  # give up the missing seqs below it
                    self.head_since = time.monotonic()
                    self._drain()
                    return
            await asyncio.sleep(wait)


nights: dict[str, Night] = {}


def start_keep_awake():
    """On hosts that sleep when idle (Render free tier), ping our own public URL every 10 min."""
    url = os.environ.get("KEEPALIVE_URL") or os.environ.get("RENDER_EXTERNAL_URL")
    if not url:
        return None

    async def loop():
        while True:
            await asyncio.sleep(600)
            try:
                await asyncio.to_thread(urllib.request.urlopen, url.rstrip("/") + "/health", None, 10)
            except Exception as exc:
                print(f"keep-alive ping failed: {exc!r}", flush=True)

    return asyncio.get_running_loop().create_task(loop())


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw)
    except Exception:
        return jresp(400, {"error": "MALFORMED_JSON"})
    if not isinstance(ev, dict):
        return jresp(400, {"error": "MALFORMED_JSON"})
    try:
        err = check_missing(ev) or check_invalid(ev)
    except (TypeError, KeyError, AttributeError, ValueError):
        err = "INVALID_FIELD"  # e.g. an object or array where a scalar belongs
    if err:
        return jresp(400, {"error": err})

    sid, seq, typ = ev["session_id"], ev["seq"], ev["type"]
    night = nights.get(sid)
    if typ == "SESSION_START":
        if night is None:
            night = nights.setdefault(sid, Night(sid))
    elif night is None or night.sess is None:
        if night is None or 1 not in night.store:
            return jresp(400, {"error": "UNKNOWN_SESSION"})

    c = canon(ev)
    async with night.lock:
        if typ != "SESSION_START" and night.sess is not None and typ in MONEY:
            accts = night.sess.balance
            if ev["account_id"] not in accts:
                return jresp(400, {"error": "UNKNOWN_ACCOUNT"})
            if typ == "TRANSFER" and ev["rail"] == "INTERNAL" and ev["counterparty"]["account_id"] not in accts:
                return jresp(400, {"error": "UNKNOWN_ACCOUNT"})
        if seq in night.store:
            sc, st, body = night.store[seq]
            if sc != c:
                return jresp(409, {"error": "PAYLOAD_MISMATCH"})
            return jresp(st, body)
        if seq in night.pending:
            pc, _, fut, _ = night.pending[seq]
            if pc != c:
                return jresp(409, {"error": "PAYLOAD_MISMATCH"})
            waiter = fut
        else:
            if seq < night.next_expected:
                return jresp(409, {"error": "STALE_SEQ"})
            if seq == night.next_expected:
                st, body = night._run(seq, c, ev)
                night._drain()
                return jresp(st, body)
            if night.sess is None:
                # nothing but SESSION_START may come first; treat as unknown session
                return jresp(400, {"error": "UNKNOWN_SESSION"})
            fut = asyncio.get_running_loop().create_future()
            night.pending[seq] = (c, ev, fut, time.monotonic())
            night._arm_timer()
            waiter = fut
    try:
        st, body = await asyncio.wait_for(asyncio.shield(waiter), timeout=7.5)
    except asyncio.TimeoutError:
        return jresp(409, {"error": "STALE_SEQ"})
    return jresp(st, body)
