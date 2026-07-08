from __future__ import annotations

import json
import unittest

from kalshi import ask_levels, book_depth, get_market, get_markets, get_orderbook


class FakeResponse:
    def __init__(self, payload: object):
        self.text = json.dumps(payload)

    def raise_for_status(self) -> None:
        return None


class FakeSession:
    def __init__(self, responses: list[FakeResponse]):
        self.responses = responses
        self.calls: list[dict[str, object]] = []

    def get(self, url, params, timeout):
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        return self.responses[len(self.calls) - 1]


class MarketsTests(unittest.TestCase):
    def test_get_markets_follows_cursor_pagination(self):
        session = FakeSession(
            [
                FakeResponse({"markets": [{"ticker": "M1"}, {"ticker": "M2"}], "cursor": "next-1"}),
                FakeResponse({"markets": [{"ticker": "M3"}], "cursor": ""}),
            ]
        )

        markets = get_markets(session=session, series_ticker="KXMLBGAME", status="open")

        self.assertEqual([m["ticker"] for m in markets], ["M1", "M2", "M3"])
        self.assertEqual(len(session.calls), 2)
        first, second = session.calls
        self.assertIn("/trade-api/v2/markets", first["url"])
        self.assertEqual(first["params"]["series_ticker"], "KXMLBGAME")
        self.assertEqual(first["params"]["status"], "open")
        self.assertNotIn("cursor", first["params"])
        self.assertEqual(second["params"]["cursor"], "next-1")

    def test_get_markets_stops_at_max_pages(self):
        session = FakeSession(
            [FakeResponse({"markets": [{"ticker": f"M{i}"}], "cursor": "more"}) for i in range(3)]
        )

        markets = get_markets(session=session, max_pages=3)

        self.assertEqual(len(markets), 3)
        self.assertEqual(len(session.calls), 3)

    def test_get_markets_warns_on_page_cap_truncation(self):
        # audit L7: hitting the cap with a cursor remaining used to be silent
        import io
        from contextlib import redirect_stderr

        session = FakeSession(
            [FakeResponse({"markets": [{"ticker": f"M{i}"}], "cursor": "more"}) for i in range(2)]
        )
        buf = io.StringIO()
        with redirect_stderr(buf):
            markets = get_markets(session=session, max_pages=2)
        self.assertEqual(len(markets), 2)
        self.assertIn("WARNING: kalshi get_markets truncated at 2 pages", buf.getvalue())

    def test_get_markets_no_warning_when_drained(self):
        import io
        from contextlib import redirect_stderr

        session = FakeSession(
            [FakeResponse({"markets": [{"ticker": "M1"}], "cursor": ""})]
        )
        buf = io.StringIO()
        with redirect_stderr(buf):
            get_markets(session=session)
        self.assertEqual(buf.getvalue(), "")

    def test_get_market_unwraps_envelope(self):
        session = FakeSession([FakeResponse({"market": {"ticker": "M1", "yes_ask": 56}})])

        market = get_market("M1", session=session)

        self.assertEqual(market["yes_ask"], 56)
        self.assertIn("/markets/M1", session.calls[0]["url"])


class OrderbookTests(unittest.TestCase):
    # live format: orderbook_fp with dollar-string prices, fractional counts,
    # bids ascending (best bid last)
    RAW = {
        "orderbook_fp": {
            "yes_dollars": [["0.4000", "100.00"], ["0.4100", "50.00"]],
            "no_dollars": [["0.4400", "80.00"], ["0.4500", "60.50"]],
        }
    }

    def test_get_orderbook_normalizes_null_sides(self):
        session = FakeSession(
            [FakeResponse({"orderbook_fp": {"yes_dollars": None, "no_dollars": [["0.4500", "60.00"]]}})]
        )

        book = get_orderbook("M1", session=session)

        self.assertEqual(book["yes"], [])
        self.assertEqual(book["no"], [(0.45, 60.0)])

    def test_get_orderbook_falls_back_to_legacy_cents_format(self):
        session = FakeSession([FakeResponse({"orderbook": {"yes": [[40, 100]], "no": [[45, 60]]}})])

        book = get_orderbook("M1", session=session)

        self.assertEqual(book["yes"], [(0.40, 100.0)])
        self.assertEqual(book["no"], [(0.45, 60.0)])

    def test_ask_levels_cross_the_opposite_bids(self):
        session = FakeSession([FakeResponse(self.RAW)])
        book = get_orderbook("M1", session=session)

        yes_asks = ask_levels(book, "yes")
        no_asks = ask_levels(book, "no")

        # buying YES crosses NO bids: 1-0.45=0.55 x60.5 then 1-0.44=0.56 x80
        self.assertEqual(yes_asks, [(0.55, 60.5), (0.56, 80.0)])
        # buying NO crosses YES bids: 1-0.41=0.59 x50 then 1-0.40=0.60 x100
        self.assertEqual(no_asks, [(0.59, 50.0), (0.60, 100.0)])
        # whole contracts only: floor(60.5) + 80
        self.assertEqual(book_depth(yes_asks), 140)

    def test_ask_levels_rejects_unknown_side(self):
        with self.assertRaises(ValueError):
            ask_levels({"yes": [], "no": []}, "maybe")


if __name__ == "__main__":
    unittest.main()
