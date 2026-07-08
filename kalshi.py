from __future__ import annotations

import argparse
import json
import sys
from typing import Any

import requests

from hedge import fill_from_book


BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
SIDES = ("yes", "no")
MAX_PAGES = 20


def _get_json(session: Any, url: str, params: dict[str, str] | None) -> Any:
    response = session.get(url, params=params, timeout=30)
    response.raise_for_status()
    return json.loads(response.text)


def get_markets(
    session: Any = requests,
    base_url: str = BASE_URL,
    *,
    series_ticker: str | None = None,
    event_ticker: str | None = None,
    status: str | None = None,
    tickers: str | None = None,
    limit: int = 1000,
    max_pages: int = MAX_PAGES,
) -> list[dict[str, Any]]:
    markets: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(max_pages):
        params: dict[str, str] = {"limit": str(limit)}
        if series_ticker:
            params["series_ticker"] = series_ticker
        if event_ticker:
            params["event_ticker"] = event_ticker
        if status:
            params["status"] = status
        if tickers:
            params["tickers"] = tickers
        if cursor:
            params["cursor"] = cursor
        payload = _get_json(session, f"{base_url}/markets", params)
        markets.extend(payload.get("markets") or [])
        cursor = payload.get("cursor")
        if not cursor:
            break
    if cursor:
        # audit L7: the page cap used to truncate silently — callers read a
        # partial market list as if it were the whole series
        print(f"WARNING: kalshi get_markets truncated at {max_pages} pages "
              f"({len(markets)} markets, cursor remained)", file=sys.stderr)
    return markets


def get_market(ticker: str, session: Any = requests, base_url: str = BASE_URL) -> dict[str, Any]:
    payload = _get_json(session, f"{base_url}/markets/{ticker}", None)
    return payload.get("market") or {}


def _normalized_side(book: dict[str, Any], side: str) -> list[tuple[float, float]]:
    dollars = book.get(f"{side}_dollars")
    if dollars is not None:
        return [(float(price), float(count)) for price, count in dollars]
    # legacy format: integer cents and whole-contract counts
    return [(int(price) / 100, float(count)) for price, count in (book.get(side) or [])]


def get_orderbook(ticker: str, session: Any = requests, base_url: str = BASE_URL) -> dict[str, list[tuple[float, float]]]:
    """Resting bids per side as (price_dollars, contracts), from the
    fractional (`orderbook_fp`, dollar-string) or legacy cents format."""
    payload = _get_json(session, f"{base_url}/markets/{ticker}/orderbook", None)
    book = payload.get("orderbook_fp") or payload.get("orderbook") or {}
    return {side: _normalized_side(book, side) for side in SIDES}


def ask_levels(orderbook: dict[str, list[tuple[float, float]]], side: str) -> list[tuple[float, float]]:
    """Executable taker prices for buying `side`, cheapest first.

    The book lists resting bids per side; buying one side crosses against
    the other side's bids at (1 - bid).
    """
    if side not in SIDES:
        raise ValueError(f"side must be one of {SIDES}")
    opposite = "no" if side == "yes" else "yes"
    levels: list[tuple[float, float]] = []
    for bid, count in orderbook.get(opposite) or []:
        price = round(1.0 - float(bid), 4)
        if count > 0 and 0 < price < 1:
            levels.append((price, float(count)))
    return sorted(levels, key=lambda level: level[0])


def book_depth(levels: list[tuple[float, float]]) -> int:
    """Whole contracts fillable across the levels."""
    return sum(int(count) for _, count in levels if count > 0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only Kalshi market data client.")
    sub = parser.add_subparsers(dest="command", required=True)

    markets_parser = sub.add_parser("markets", help="list markets")
    markets_parser.add_argument("--series")
    markets_parser.add_argument("--event")
    markets_parser.add_argument("--status")

    orderbook_parser = sub.add_parser("orderbook", help="show executable ask levels")
    orderbook_parser.add_argument("--ticker", required=True)

    quote_parser = sub.add_parser("quote", help="depth-weighted cost of a taker fill")
    quote_parser.add_argument("--ticker", required=True)
    quote_parser.add_argument("--side", choices=SIDES, required=True)
    quote_parser.add_argument("--contracts", type=int, required=True)

    args = parser.parse_args()

    if args.command == "markets":
        markets = get_markets(series_ticker=args.series, event_ticker=args.event, status=args.status)
        for market in markets:
            yes_bid = market.get("yes_bid_dollars") or market.get("yes_bid")
            yes_ask = market.get("yes_ask_dollars") or market.get("yes_ask")
            print(
                f"{market.get('ticker')} | {market.get('status')} | "
                f"yes_bid={yes_bid} yes_ask={yes_ask} | {market.get('title')}"
            )
        print(f"markets={len(markets)}")
        return 0

    orderbook = get_orderbook(args.ticker)
    if args.command == "orderbook":
        for side in SIDES:
            levels = ask_levels(orderbook, side)
            print(f"{side} asks (depth={book_depth(levels)}):")
            for price, count in levels:
                print(f"  {price:.2f} x {count}")
        return 0

    levels = ask_levels(orderbook, args.side)
    fill = fill_from_book(levels, args.contracts)
    print(f"filled={fill.contracts}/{args.contracts} exhausted={fill.exhausted}")
    print(f"average_price={fill.average_price:.4f}")
    print(f"cost=${fill.cost:.2f}")
    print(f"fee=${fill.fee:.2f}")
    print(f"total=${fill.cost + fill.fee:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
