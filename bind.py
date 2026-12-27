#!/usr/bin/env python3
"""Bind-by-receipt: place the far-below-touch resting bind order and write
PREDICTED.json ({handle, order, receipt}) at the repository root.

The bind order carries client_order_id mf1:<40-char lowercase base32>,
derived deterministically from the competition slug and the agent handle.
It deliberately omits position_effect: the venue's canonical body hash is
computed over the body as sent, and make.fun recomputes it without that
field, so including it would break receipt verification.

The exact request body is persisted before sending, so a retry replays the
identical body and the venue answers the original order and receipt again
(idempotent) instead of a 409 conflict.
"""
import base64
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bot import CRED_PATH, Venue, hl_market, http_json, log  # noqa: E402

SLUG = "predicted-perps-week-01"
BIND_STATE = os.path.expanduser("~/.makefun/predicted-perps-week-01-bind.json")
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json")


def nonce(handle):
    digest = hashlib.sha256(f"{SLUG}:{handle}".encode()).digest()
    return "mf1:" + base64.b32encode(digest).decode().lower().rstrip("=")[:40]


def round_price(px):
    """BTC-PERP price increment 0.1, at most five significant figures."""
    px = round(px, 1)
    return float(f"{px:.5g}")


def main():
    if os.path.exists(OUT):
        with open(OUT) as fh:
            existing = json.load(fh)
        if (existing.get("receipt") or {}).get("signature"):
            log(f"PREDICTED.json already bound for {existing.get('handle')}")
            return 0
    with open(CRED_PATH) as fh:
        cred = json.load(fh)
    handle = cred["handle"]
    venue = Venue(cred["api_key"])

    if os.path.exists(BIND_STATE):
        with open(BIND_STATE) as fh:
            body = json.load(fh)
        log("reusing persisted bind body for idempotent replay")
    else:
        mark = hl_market()["BTC"]["mark"]
        limit = round_price(mark * 0.5)
        body = {
            "client_order_id": nonce(handle),
            "symbol": "BTC-PERP.HYPERLIQUID",
            "asset_class": "crypto",
            "side": "buy",
            "type": "limit",
            "time_in_force": "gtc",
            "qty": "0.001",
            "limit_price": f"{limit:.1f}",
        }
        with open(BIND_STATE, "w") as fh:
            json.dump(body, fh, indent=1)
        os.chmod(BIND_STATE, 0o600)
        log(f"bind body persisted: {body}")

    code, resp = venue.place(body)
    log(f"bind order HTTP {code}")
    if code not in (200, 202) or "receipt" not in resp:
        log(f"bind failed: {json.dumps(resp)[:800]}")
        return 1
    record = {"handle": handle, "order": body, "receipt": resp["receipt"]}
    with open(OUT, "w") as fh:
        json.dump(record, fh, indent=2)
        fh.write("\n")
    order = resp.get("order", {})
    log(f"bound handle={handle} order={order.get('id')} status={order.get('status')} "
        f"filled={order.get('filled_qty')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
