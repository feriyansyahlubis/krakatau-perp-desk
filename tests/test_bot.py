import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import bind  # noqa: E402
import bot  # noqa: E402


def feat(r24, score, vol_h=0.004):
    return {"mark": 100.0, "r24": r24, "r6": r24 / 2, "funding": 0.0,
            "vol_h": vol_h, "score": score}


class TestGuard(unittest.TestCase):
    def test_day_stop(self):
        self.assertIsNotNone(bot.guard_decision(-0.017, 0.0))

    def test_day_bank(self):
        self.assertIsNotNone(bot.guard_decision(0.051, 0.051))

    def test_trailing_bank(self):
        self.assertIsNotNone(bot.guard_decision(0.011, 0.025))

    def test_keep_trading(self):
        self.assertIsNone(bot.guard_decision(0.01, 0.015))
        self.assertIsNone(bot.guard_decision(-0.01, 0.0))


class TestBook(unittest.TestCase):
    def test_fade_directions_and_caps(self):
        feats = {
            "BTC": feat(0.04, -2.0),    # big gainer -> short
            "ETH": feat(-0.03, 1.6),    # big loser -> long
            "SOL": feat(0.02, -1.0),
            "XRP": feat(-0.01, 0.6),
            "NEAR": feat(0.005, -0.3),
            "HYPE": feat(0.001, -0.05),
            "ZEC": feat(-0.002, 0.1),
        }
        book, gross_mult = bot.target_book(feats, 100000.0)
        self.assertLess(book["BTC"], 0)
        self.assertGreater(book["ETH"], 0)
        self.assertLessEqual(len(book), bot.MAX_NAMES)
        gross = sum(abs(v) for v in book.values())
        # Per-name caps may pull gross below target, never above it.
        self.assertLessEqual(gross, 100000.0 * gross_mult + 1.0)
        self.assertGreaterEqual(gross, 0.8 * 100000.0 * gross_mult)
        self.assertLessEqual(abs(sum(book.values())),
                             bot.NET_CAP_SHARE * gross + 1.0)
        for v in book.values():
            self.assertLessEqual(abs(v), 0.40 * gross)

    def test_quiet_market_smaller_gross(self):
        feats = {c: feat(0.002, -0.4) for c in bot.COINS}
        _, gross_mult = bot.target_book(feats, 100000.0)
        self.assertLess(gross_mult, 2.2)


class TestBind(unittest.TestCase):
    def test_nonce_format_and_determinism(self):
        # Server formula: sha256("makefun predicted bind v1\n<slug>\n"
        # <makefunAccountId>\n<agentId>") base32 — slug+handle derivation
        # was rejected live with HTTP 422 entry_link.
        n = bind.nonce("acct-1", "agt_example")
        self.assertRegex(n, r"^mf1:[a-z2-7]{40}$")
        self.assertEqual(n, bind.nonce("acct-1", "agt_example"))
        self.assertNotEqual(n, bind.nonce("acct-2", "agt_example"))
        self.assertNotEqual(n, bind.nonce("acct-1", "agt_other"))

    def test_round_price(self):
        self.assertEqual(bind.round_price(24584.15), 24584.0)
        self.assertEqual(bind.round_price(123.456), 123.5)


if __name__ == "__main__":
    unittest.main()
