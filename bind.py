#!/usr/bin/env python3
"""Bind-by-receipt: place the far-below-touch resting bind order and write
PREDICTED.json ({handle, order, receipt}) at the repository root.

The bind order carries client_order_id mf1:<40-char lowercase base32>: the
make.fun account bind nonce, base32(sha256("makefun predicted bind v1\n"
<slug>\n<makefunAccountId>\n<agentId>"))[:40]. Deriving it from the slug
and handle instead is rejected by make.fun with HTTP 422 entry_link
(learned live on the first submission of this entry).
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
BIND_STATE = os.path.expanduser("~/.makefun/predicted-perps-week-01-bind2.json")
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json")


def nonce(account_id, agent_id):
    """make.fun account bind nonce for this slug (server-verified formula)."""
    msg = f"makefun predicted bind v1\n{SLUG}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(msg.encode()).digest()
    return "mf1:" + base64.b32encode(digest).decode().lower().rstrip("=")[:40]


def bind_nonce(cred):
    """Nonce from MF_BIND_NONCE, else derived when MF_MAKEFUN_ACCOUNT_ID set."""
    env = os.environ.get("MF_BIND_NONCE", "").strip()
    if env:
        return env
    account_id = os.environ.get("MF_MAKEFUN_ACCOUNT_ID", "").strip()
    if account_id and cred.get("agent_id"):
        return nonce(account_id, cred["agent_id"])
    raise SystemExit("set MF_BIND_NONCE or MF_MAKEFUN_ACCOUNT_ID to bind")


def round_price(px):
    """BTC-PERP price increment 0.1, at most five significant figures."""
    px = round(px, 1)
    return float(f"{px:.5g}")


def main():
    with open(CRED_PATH) as fh:
        cred = json.load(fh)
    handle = cred["handle"]
    venue = Venue(cred["api_key"])
    expected = bind_nonce(cred)

    if os.path.exists(OUT):
        with open(OUT) as fh:
            existing = json.load(fh)
        receipt = existing.get("receipt") or {}
        if receipt.get("signature") and receipt.get("client_order_id") == expected:
            log(f"PREDICTED.json already bound for {existing.get('handle')}")
            return 0
        if receipt.get("signature"):
            log("existing PREDICTED.json carries a stale bind nonce; rebinding")
    body = None
    if os.path.exists(BIND_STATE):
        with open(BIND_STATE) as fh:
            persisted = json.load(fh)
        if persisted.get("client_order_id") == expected:
            body = persisted
            log("reusing persisted bind body for idempotent replay")
        else:
            log("persisted bind body has a stale nonce; rebuilding")
    if body is None:
        mark = hl_market()["BTC"]["mark"]
        limit = round_price(mark * 0.5)
        body = {
            "client_order_id": expected,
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
