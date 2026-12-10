"""Replay Night_Watch_Night_0.json against a running server, honoring ooo waves.

usage: python tests/replay_night0.py [base_url] [session_suffix]
"""
import asyncio
import json
import sys
import pathlib

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
SUFFIX = sys.argv[2] if len(sys.argv) > 2 else ""
DATA = json.loads((pathlib.Path(__file__).parent.parent / "docs" / "Night_Watch_Night_0.json").read_text(encoding="utf-8"))


def diff(exp, got, path=""):
    out = []
    if isinstance(exp, dict) and isinstance(got, dict):
        for k in exp:
            if k == "explanation":
                continue
            if k not in got:
                out.append(f"{path}.{k} missing")
            else:
                out += diff(exp[k], got[k], f"{path}.{k}")
    elif type(exp) is not type(got) or exp != got:
        out.append(f"{path}: expected {exp!r} got {got!r}")
    return out


async def main():
    dels = DATA["deliveries"]
    for d in dels:
        d["event"]["session_id"] += SUFFIX
    fails = 0
    async with httpx.AsyncClient(timeout=10) as c:
        i = 0
        while i < len(dels):
            d = dels[i]
            if d["wave"] == "ooo":
                block = [x for x in dels[i:] if x["wave"] == "ooo" and x.get("block") == d.get("block")]
                order = DATA["waves"][d.get("block", 0)]["order"]
                byseq = {x["event"]["seq"]: x for x in block}

                async def send(x, delay):
                    await asyncio.sleep(delay)
                    return x, await c.post(f"{BASE}/decide", json=x["event"])
                res = await asyncio.gather(*[send(byseq[s], k * 0.05) for k, s in enumerate(order)])
                i += len(block)
            else:
                res = [(d, await c.post(f"{BASE}/decide", json=d["event"]))]
                i += 1
            for x, r in res:
                errs = [] if r.status_code == x["status"] else [f"status {r.status_code} != {x['status']}"]
                errs += diff(x["body"], r.json())
                tag = "OK " if not errs else "BAD"
                fails += bool(errs)
                print(tag, x["event"]["seq"], x["event"]["type"], errs or "")
    print("mismatches:", fails)
    return fails


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
