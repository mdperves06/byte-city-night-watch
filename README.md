# Night Watch — Byte City Bank real-time rule engine

BYTE CITY AI Hackathon · RUET CSE Fest 2K27 · Mission 01 (online preliminary).

An HTTP service that receives every event of a simulated banking night, puts the night back in order,
keeps balances/holds/freezes, compiles the risk desk's spoken-English rules into exact rules, and returns
one decision per event.

## API

| Method | Path      | Purpose |
|--------|-----------|---------|
| GET    | `/health` | `{"status":"ok"}` |
| POST   | `/decide` | one event in, one decision out (Problem Statement §7–§8) |

Errors: `400` `MALFORMED_JSON` / `MISSING_FIELD` / `INVALID_FIELD` / `UNKNOWN_TYPE` / `UNKNOWN_SESSION` /
`UNKNOWN_ACCOUNT`, `409` `PAYLOAD_MISMATCH` / `STALE_SEQ`, `422` `COMPILATION_FAILED`.

## Tech stack

- Python 3.11, FastAPI, Uvicorn (single worker, in-memory state per `session_id`)
- No database: each night is small and lives in memory for the evaluation window

## How it works

| Module | Responsibility |
|---|---|
| `nightwatch/app.py` | HTTP, per-session `asyncio.Lock`, seq ordering, gap timeout (`config.gap_timeout_ms`), give-up → `STALE_SEQ`, idempotent replay of stored responses (payload compared without `received_at`) |
| `nightwatch/validate.py` | Request validation in the order of §8.4; strict JSON types (booleans are not integers) |
| `nightwatch/compiler.py` | Deterministic English → rule compiler following Rule Language §1.7 and the §2 keyword table |
| `nightwatch/engine.py` | Decision pipeline §10.2, holds and analyst capacity, verdicts, freeze, INTERNAL credits, every built-in fact and feature of the keyword table, strict operators |

**Ordering.** Events are processed strictly in `seq` order under the session lock. An early event is buffered;
if the missing seq does not arrive within the gap timeout it is given up and the night moves on. A late copy of
a given-up seq gets `409 STALE_SEQ`. A duplicate gets the stored response byte for byte, even after a rules change.

**Rule compiler.** Each rule text is split into outcome (decision, reason, freeze, stop) and condition. Quoted
values, parentheses, event-kind lists and value lists are masked; the condition is tokenized into clauses and
connectors (`both…and`, `either…or`, `all of these:`, `any one of these:`, `N things:`, `it is not the case that`)
and parsed into `all` / `any` / `not`. Every clause is matched to exactly one keyword by its meaning — measure,
event kinds, key, window, filter and whether the current event counts. A phrase that matches no keyword exactly
(e.g. a window the table does not define, a risk score) compiles to an undefined fact, which reads as missing.

**Multiple matched rules.** Final decision is the strictest matched (DECLINE > HOLD > APPROVE); `reason_codes`
are the matched rules' reasons in evaluation order (deduplicated, `NONE` dropped when another reason exists).

## Specification coverage

| Area (spec section) | Behaviour | Proven by |
|---|---|---|
| API (PS §5, §8) | `/health`; one JSON body per event; non-money events get the plain ACK | `replay_night0.py` |
| Validation (PS §8.4) | 400 codes in order; strict types (bool ≠ int, positive int amount, `+06:00` timestamps, enums, `first_seen` key required); a 400 changes nothing and does not take its seq | `test_validation_codes`, `test_wrong_shapes_are_400_not_500` |
| Ordering (PS §6, §6.2) | seq order per night; early events buffered; gap given up after `gap_timeout_ms` (waits while a burst is still arriving, capped at 3 s); late copy → `409 STALE_SEQ`; every answer within 8 s | `test_gap_timeout_and_stale`, Night 0 ooo wave |
| Idempotency (PS §6) | duplicate → exactly the first response (also after a rules change, also a stored 422); different payload → `409 PAYLOAD_MISMATCH` | `test_duplicates_mismatch_and_rules_change` |
| Rule language (RL §1.1–1.4) | priority then id order; disabled rules skipped; stop only when matched; empty all/any; missing/null/type mismatch → false except `is_missing`; strict `eq`/`in`; NFC + lower-case `contains_any` | `test_engine_semantics.py`, `test_operators_strict` |
| Compiler (RL §1.7, §2) | every keyword of the table, every condition shape, enum plain words, typed values, undefined windows/keys → missing | `test_compiler_phrasings.py` (≈60 phrasings) |
| Facts (PS §8.2, RL §1.5–1.6) | every built-in fact and feature read by an enabled rule, `null` when missing; no `event.*`; windows `[t−W, t]`; current event only where the table says so; history includes events before a RULES_UPDATE | `test_engine_semantics.py` |
| Bank (PS §10) | pipeline steps 1–7; HOLD reserves; capacity per Dhaka clock hour; FREEZE; INTERNAL credit; verdicts release/capture; FRAUD marks payee | `test_engine_semantics.py`, `test_hold_capacity_freeze_internal_and_verdicts` |
| Concurrency & isolation (PS §12) | per-night lock, nights in parallel; 30 simultaneous same-account withdrawals never overdraw | `test_concurrent_withdrawals_no_overdraft`, `test_parallel_sessions_isolated` |

## Run locally

```bash
pip install -r requirements.txt
uvicorn nightwatch.app:app --host 0.0.0.0 --port 8000 --workers 1
```

## Tests

```bash
pip install httpx pytest anyio
python -m pytest -q tests/                       # unit + HTTP tests
python tests/replay_night0.py http://127.0.0.1:8000   # replays Night 0, diffs every field
```

## Deploy

Docker (any host): `docker build -t night-watch . && docker run -p 8000:8000 night-watch`.
Render: "New → Blueprint" on this repo uses `render.yaml`. Always run **one** worker: state is in memory.

## Credits

- [FastAPI](https://fastapi.tiangolo.com/) (MIT) and [Uvicorn](https://www.uvicorn.org/) (BSD) — web framework and server
- [pytest](https://pytest.org/), [HTTPX](https://www.python-httpx.org/), [AnyIO](https://anyio.readthedocs.io/) — testing only
- `docs/Night_Watch_Night_0.json` — official Night 0 companion file from the organisers, used as a regression fixture

## AI tools used

- **Claude (Anthropic) via Claude Code** — AI coding assistant used to help write and test this code.
- Rule compilation at runtime is deterministic (no external API calls), so decisions are reproducible and fast.
