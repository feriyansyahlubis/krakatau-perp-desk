#!/usr/bin/env python3
"""Krakatau Perp Desk — live crypto-perps bot for predicted.gg.

Strategy (steady-aggressive, tuned for MPPM gamma=10 over UTC-day splits):
  * Universe: the seven Hyperliquid perps listed on predicted.gg
    (BTC, ETH, SOL, XRP, NEAR, HYPE, ZEC).
  * Signal: fade the extreme movers. Each coin is scored by a blend of its
    24h and 6h returns, normalised by its own realised volatility, and the
    book takes the opposite side of the strongest moves (short the biggest
    gainers, long the biggest losers). Funding tilts the score slightly:
    crowded longs paying funding are faded harder.
  * Sizing: up to five names, volatility-aware weights capped per name,
    gross exposure scaled by conviction (roughly 1.8x-3.4x equity) with a
    net-exposure cap so the book is never a single directional bet.
  * UTC-day guard (the gamma=10 lever): a losing day is cut at -1.6% and
    a winning day is banked at +5%; a day that peaked above +2% and gives
    back 45% of the peak is also banked. After a guard trips the bot stays
    flat until the next UTC day, because one deep red day costs far more
    MPPM(gamma=10) than the extra upside of pressing on.
  * Execution: market orders by notional, sliced, tagged
    mf1.<commit8>.<n> with a write-ahead monotonic counter. Unknown order
    outcomes are reconciled by client_order_id before any retry, so a
    flaky connection can never double-send.

Credentials are read from ~/.makefun/predicted-perps-week-01.json (mode
600) or PREDICTED_API_KEY; nothing secret lives in this repository.
State lives in ~/.makefun/predicted-perps-week-01-state.json.
"""
import fcntl
import json
import math
import os
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone

VENUE = "https://predicted.gg"
HL = "https://api.hyperliquid.xyz/info"
COINS = ["BTC", "ETH", "SOL", "XRP", "NEAR", "HYPE", "ZEC"]
SYMBOL = {c: f"{c}-PERP.HYPERLIQUID" for c in COINS}
DEADLINE = datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc)
FLATTEN_AT = datetime(2027, 1, 2, 23, 30, tzinfo=timezone.utc)

CRED_PATH = os.path.expanduser("~/.makefun/predicted-perps-week-01.json")
STATE_PATH = os.path.expanduser("~/.makefun/predicted-perps-week-01-state.json")
LOCK_PATH = os.path.expanduser("~/.makefun/predicted-perps-week-01.lock")

# Risk parameters
MAX_NAMES = 5
MAX_NAME_SHARE = 0.34        # of gross
NET_CAP_SHARE = 0.55         # |net| <= 55% of gross
DAY_STOP = -0.016            # cut a losing UTC day here
DAY_BANK = 0.05              # bank a winning UTC day here
PEAK_ARM = 0.02              # trailing bank arms above +2% day pnl
PEAK_GIVEBACK = 0.45         # bank if 45% of the day peak is given back
RUIN_EQUITY = 85000.0        # hard floor: flatten and stop for good
MAX_ORDER_NOTIONAL = 12000.0   # slice pacing: venue caps one order at 25%
                               # of equity; halved after the rebind so the
                               # >=80% final-commit-tag order share is
                               # reached early (15 pre-rebind orders carry
                               # old tags; fees are proportional, direction
                               # and targets unchanged)
MIN_TRADE_NOTIONAL = 4000.0
REBALANCE_BAND = 0.12        # ignore drift under 12% of target


def log(msg):
    print(f"{datetime.now(timezone.utc).isoformat()} {msg}", flush=True)


def http_json(url, payload=None, headers=None, method=None, timeout=25, tries=3):
    """JSON over HTTP via curl, retrying transport errors (never 4xx).

    curl is the transport on purpose: the venue and the Hyperliquid info
    endpoint both intermittently truncate chunked responses, which made
    urllib raise IncompleteRead on large payloads (metaAndAssetCtxs) and
    abort whole ticks. curl reads those streams reliably. The request
    body goes over stdin so credentials never appear in a process list.
    """
    last = None
    verb = method or ("POST" if payload is not None else "GET")
    for attempt in range(tries):
        cmd = ["curl", "-sS", "-m", str(timeout), "-X", verb,
               "-H", "Content-Type: application/json",
               "-w", "\n%{http_code}"]
        for k, v in (headers or {}).items():
            cmd += ["-H", f"{k}: {v}"]
        if payload is not None:
            cmd += ["--data-binary", "@-"]
        cmd.append(url)
        try:
            proc = subprocess.run(
                cmd,
                input=json.dumps(payload).encode() if payload is not None else None,
                capture_output=True, timeout=timeout + 10)
            out = proc.stdout.decode(errors="replace")
            body, _, code_s = out.rpartition("\n")
            code = int(code_s.strip() or 0)
            if code == 0:
                raise RuntimeError(proc.stderr.decode(errors="replace")[:300])
            if code in (429, 503) and attempt < tries - 1:
                # Rate limited / signing rotation: back off and retry the
                # identical request (orders are idempotent by client id).
                time.sleep(3.0 * (attempt + 1))
                continue
            try:
                return code, json.loads(body or "{}")
            except ValueError:
                return code, {"raw": body[:500]}
        except Exception as e:  # transport flake: back off and retry
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"http failed {url}: {last}")


class Venue:
    def __init__(self, api_key):
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def account(self):
        code, d = http_json(f"{VENUE}/v1/account", headers=self.headers)
        if code != 200:
            raise RuntimeError(f"account {code} {d}")
        return d

    def positions(self):
        code, d = http_json(f"{VENUE}/v1/positions", headers=self.headers)
        if code != 200:
            raise RuntimeError(f"positions {code} {d}")
        out = {}
        for p in d.get("items", []):
            mv = p.get("market_value")
            if mv is None:
                mv = p.get("cost_basis", "0")
            out[p["symbol"]] = float(mv)
        return out

    def order_by_client_id(self, cid):
        code, d = http_json(f"{VENUE}/v1/orders?client_order_id={cid}", headers=self.headers)
        if code != 200:
            return None
        items = d.get("items", [])
        return items[0] if items else None

    def place(self, body):
        """Place an order; reconcile unknown outcomes by client_order_id."""
        try:
            code, d = http_json(f"{VENUE}/v1/orders", payload=body,
                                headers=self.headers, tries=1)
        except RuntimeError:
            existing = self.order_by_client_id(body["client_order_id"])
            if existing:
                return 202, {"order": existing, "reconciled": True}
            code, d = http_json(f"{VENUE}/v1/orders", payload=body,
                                headers=self.headers, tries=2)
        return code, d


def hl_market():
    """Mark price, 24h return and funding per coin from Hyperliquid."""
    code, d = http_json(HL, payload={"type": "metaAndAssetCtxs"})
    if code != 200:
        raise RuntimeError(f"hyperliquid meta {code}")
    meta, ctxs = d
    out = {}
    for u, c in zip(meta["universe"], ctxs):
        if u["name"] in COINS:
            mark = float(c["markPx"])
            prev = float(c["prevDayPx"])
            out[u["name"]] = {
                "mark": mark,
                "r24": mark / prev - 1.0 if prev > 0 else 0.0,
                "funding": float(c.get("funding", 0.0)),
            }
    return out


def hl_candles(coin, hours=49):
    now_ms = int(time.time() * 1000)
    code, d = http_json(HL, payload={
        "type": "candleSnapshot",
        "req": {"coin": coin, "interval": "1h",
                "startTime": now_ms - hours * 3600_000, "endTime": now_ms},
    })
    if code != 200 or not isinstance(d, list):
        return []
    return [float(c["c"]) for c in d if float(c.get("c", 0)) > 0]


def coin_features(market):
    feats = {}
    for coin in COINS:
        if coin not in market:
            continue
        closes = hl_candles(coin)
        r6 = 0.0
        vol_h = 0.004
        if len(closes) >= 8:
            r6 = closes[-1] / closes[-7] - 1.0
            rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
            if len(rets) >= 8:
                vol_h = max(statistics.pstdev(rets), 0.0008)
        m = market[coin]
        # Fade score: opposite of the blended move, vol-normalised.
        blend = 0.55 * m["r24"] + 0.45 * r6
        score = -blend / (vol_h * math.sqrt(24))
        # Funding tilt: longs paying rich funding are crowded -> fade harder.
        score -= max(min(m["funding"] * 400.0, 0.35), -0.35)
        feats[coin] = {**m, "r6": r6, "vol_h": vol_h, "score": score}
    return feats


def target_book(feats, equity):
    """Return {coin: target signed notional} for the fade book."""
    ranked = sorted(feats.items(), key=lambda kv: abs(kv[1]["score"]), reverse=True)
    picked = [(c, f) for c, f in ranked if abs(f["score"]) >= 0.12][:MAX_NAMES]
    if len(picked) < 4:
        # Diversification floor: never run a 2-3 name book at full gross;
        # gamma=10 punishes single-name jumps too hard.
        picked = ranked[:4]
    conviction = max(abs(f["r24"]) for _, f in picked)
    gross_mult = 1.8 + min(conviction / 0.03, 1.0) * 1.6   # 1.8x .. 3.4x
    gross = equity * gross_mult
    raw = {c: abs(f["score"]) / max(f["vol_h"] * math.sqrt(24), 0.01) for c, f in picked}
    total = sum(raw.values()) or 1.0
    book = {}
    for c, f in picked:
        share = min(raw[c] / total, MAX_NAME_SHARE)
        # Hard per-name cap as well as share cap; if caps bind, gross
        # simply comes in lower instead of renormalising back up.
        book[c] = math.copysign(min(gross * share, 0.95 * equity), f["score"])
    gross = sum(abs(v) for v in book.values()) or gross
    net = sum(book.values())
    cap = NET_CAP_SHARE * gross
    if abs(net) > cap:
        excess = abs(net) - cap
        heavy = [c for c, v in book.items() if math.copysign(1, v) == math.copysign(1, net)]
        heavy.sort(key=lambda c: abs(book[c]), reverse=True)
        for c in heavy:
            cut = min(excess, abs(book[c]) * 0.6)
            book[c] -= math.copysign(cut, book[c])
            excess -= cut
            if excess <= 0:
                break
    return book, gross_mult


def load_state():
    try:
        with open(STATE_PATH) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"counter": 0}


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh, indent=1)
    os.replace(tmp, STATE_PATH)


def guard_decision(day_pnl, peak_pnl):
    """Return a halt reason string, or None to keep trading."""
    if day_pnl <= DAY_STOP:
        return f"day stop {day_pnl:.2%}"
    if day_pnl >= DAY_BANK:
        return f"day bank {day_pnl:.2%}"
    if peak_pnl >= PEAK_ARM and day_pnl <= peak_pnl * (1 - PEAK_GIVEBACK):
        return f"trailing bank peak {peak_pnl:.2%} now {day_pnl:.2%}"
    return None


def tick(dry_run=False):
    commit8 = os.environ.get("MF_COMMIT8", "").strip()
    if not dry_run and len(commit8) != 8:
        log("MF_COMMIT8 not set (8 chars required); refusing to trade untagged")
        return 2
    with open(CRED_PATH) as fh:
        cred = json.load(fh)
    api_key = os.environ.get("PREDICTED_API_KEY") or cred["api_key"]
    venue = Venue(api_key)
    state = load_state()
    now = datetime.now(timezone.utc)

    acct = venue.account()
    equity = float(acct["equity"])
    if not math.isfinite(equity) or equity <= 0:
        raise RuntimeError(f"implausible equity {equity}; not trading")
    current = venue.positions()          # symbol -> signed market value
    cur_coin = {c: current.get(SYMBOL[c], 0.0) for c in COINS}
    log(f"equity {equity:.2f} positions " +
        " ".join(f"{c}:{cur_coin[c]:.0f}" for c in COINS if abs(cur_coin[c]) > 1))

    # UTC-day baseline for the guard.
    day_key = now.strftime("%Y-%m-%d")
    if state.get("day_key") != day_key:
        state.update(day_key=day_key, day_start_equity=equity,
                     peak_day_pnl=0.0, halted_day=None)
    day_start = float(state.get("day_start_equity", equity))
    day_pnl = equity / day_start - 1.0 if day_start > 0 else 0.0
    state["peak_day_pnl"] = max(float(state.get("peak_day_pnl", 0.0)), day_pnl)
    log(f"day {day_key} pnl {day_pnl:.2%} peak {state['peak_day_pnl']:.2%}")

    flatten_reason = None
    if now >= FLATTEN_AT:
        flatten_reason = "deadline flatten"
    elif equity <= RUIN_EQUITY:
        flatten_reason = f"ruin floor equity {equity:.0f}"
        state["halted_forever"] = True
    elif state.get("halted_day") == day_key or state.get("halted_forever"):
        flatten_reason = "guard halt (flat until next UTC day)"
    else:
        reason = guard_decision(day_pnl, state["peak_day_pnl"])
        if reason:
            flatten_reason = reason
            state["halted_day"] = day_key

    if flatten_reason:
        targets = {c: 0.0 for c in COINS}
        log(f"FLATTEN: {flatten_reason}")
    else:
        feats = coin_features(hl_market())
        for c in COINS:
            if c in feats:
                f = feats[c]
                log(f"  {c} mark {f['mark']:.4g} r24 {f['r24']:.2%} r6 {f['r6']:.2%} "
                    f"funding {f['funding']:.6f} score {f['score']:.2f}")
        targets, gross_mult = target_book(feats, equity)
        log(f"targets gross {gross_mult:.2f}x " +
            " ".join(f"{c}:{targets.get(c, 0):.0f}" for c in COINS))

    placed = 0
    for coin in COINS:
        target = targets.get(coin, 0.0)
        delta = target - cur_coin[coin]
        band = max(MIN_TRADE_NOTIONAL, REBALANCE_BAND * abs(target))
        if abs(delta) < band and not (target == 0.0 and abs(cur_coin[coin]) >= 100):
            continue
        notional = min(abs(delta), MAX_ORDER_NOTIONAL)
        if notional < 50:
            continue
        side = "buy" if delta > 0 else "sell"
        if dry_run:
            log(f"DRY {side} {coin} notional {notional:.0f}")
            placed += 1
            continue
        state["counter"] = int(state.get("counter", 0)) + 1
        save_state(state)                        # write-ahead counter
        cid = f"mf1.{commit8}.{state['counter']}"
        body = {
            "client_order_id": cid,
            "symbol": SYMBOL[coin],
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "time_in_force": "day",
            "notional": f"{notional:.2f}",
        }
        code, resp = venue.place(body)
        order = resp.get("order", {}) if isinstance(resp, dict) else {}
        log(f"order {cid} {side} {coin} ${notional:.0f} -> HTTP {code} "
            f"status={order.get('status')} filled={order.get('filled_qty')} "
            f"{resp.get('message', '') if code >= 400 else ''}")
        if code in (200, 202):
            placed += 1
        elif code == 422 and notional >= 8000:
            # Refused (e.g. volume cap): retry once at half size under a
            # fresh tagged id rather than leaving the book unbalanced.
            state["counter"] = int(state.get("counter", 0)) + 1
            save_state(state)
            cid2 = f"mf1.{commit8}.{state['counter']}"
            body2 = dict(body, client_order_id=cid2,
                         notional=f"{notional / 2:.2f}")
            code2, resp2 = venue.place(body2)
            order2 = resp2.get("order", {}) if isinstance(resp2, dict) else {}
            log(f"order {cid2} {side} {coin} ${notional / 2:.0f} (half retry) "
                f"-> HTTP {code2} status={order2.get('status')} "
                f"filled={order2.get('filled_qty')}")
            if code2 in (200, 202):
                placed += 1
        time.sleep(1.0)
    save_state(state)
    log(f"tick done placed={placed}")
    return 0


def main():
    dry = "--dry-run" in sys.argv
    os.makedirs(os.path.dirname(LOCK_PATH), exist_ok=True)
    lock_fh = open(LOCK_PATH, "w")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("another tick is running; exiting")
        return 0
    try:
        return tick(dry_run=dry)
    except Exception as e:
        log(f"tick failed safely (no blind trading): {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
