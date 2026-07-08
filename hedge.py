from __future__ import annotations

import argparse
import math
from dataclasses import dataclass
from typing import Sequence


KALSHI_TAKER_FEE_RATE = 0.07
STAKE_TYPES = ("cash", "bonus")

# A book level is (price_in_dollars, available_contracts), best (cheapest)
# first. Counts may be fractional (Kalshi fractional trading); fills take
# whole contracts only.
BookLevels = Sequence[tuple[float, float]]


def ceil_to_cent(amount: float) -> float:
    return math.ceil(round(amount * 100, 10)) / 100


def kalshi_taker_fee(price: float, contracts: int = 1, fee_rate: float = KALSHI_TAKER_FEE_RATE) -> float:
    if price <= 0 or price >= 1:
        raise ValueError("Kalshi price must be a decimal probability between 0 and 1")
    if contracts < 0:
        raise ValueError("contracts must be non-negative")
    if contracts == 0:
        return 0.0
    return ceil_to_cent(fee_rate * contracts * price * (1 - price))


@dataclass(frozen=True)
class HedgeResult:
    contracts: int
    stake: float
    stake_type: str
    kalshi_cost: float
    fee: float
    hard_rock_wins_profit: float
    kalshi_wins_profit: float

    @property
    def locked_profit(self) -> float:
        return min(self.hard_rock_wins_profit, self.kalshi_wins_profit)

    @property
    def average_price(self) -> float:
        return self.kalshi_cost / self.contracts if self.contracts else 0.0

    @property
    def total_outlay(self) -> float:
        cash_stake = self.stake if self.stake_type == "cash" else 0.0
        return cash_stake + self.kalshi_cost + self.fee


@dataclass(frozen=True)
class BookFill:
    contracts: int
    cost: float
    fee: float
    exhausted: bool

    @property
    def average_price(self) -> float:
        return self.cost / self.contracts if self.contracts else 0.0


def _validate_legs(hr_odds: float, stake: float, stake_type: str) -> None:
    if hr_odds <= 1:
        raise ValueError("Hard Rock decimal odds must be greater than 1")
    if stake <= 0:
        raise ValueError("stake must be positive")
    if stake_type not in STAKE_TYPES:
        raise ValueError(f"stake_type must be one of {STAKE_TYPES}")


def equal_profit_contracts(hr_odds: float, stake: float, stake_type: str = "cash") -> float:
    _validate_legs(hr_odds, stake, stake_type)
    if stake_type == "cash":
        return stake * hr_odds
    return stake * (hr_odds - 1)


def _profits(
    hr_odds: float,
    stake: float,
    stake_type: str,
    contracts: int,
    kalshi_cost: float,
    fee: float,
) -> HedgeResult:
    hard_rock_wins = stake * (hr_odds - 1) - kalshi_cost - fee
    stake_lost = stake if stake_type == "cash" else 0.0
    kalshi_wins = contracts * 1.0 - kalshi_cost - fee - stake_lost
    return HedgeResult(
        contracts=contracts,
        stake=stake,
        stake_type=stake_type,
        kalshi_cost=kalshi_cost,
        fee=fee,
        hard_rock_wins_profit=hard_rock_wins,
        kalshi_wins_profit=kalshi_wins,
    )


def outcome_profits(
    hr_odds: float,
    stake: float,
    kalshi_price: float,
    contracts: int,
    stake_type: str = "cash",
) -> HedgeResult:
    _validate_legs(hr_odds, stake, stake_type)
    if contracts < 0:
        raise ValueError("contracts must be non-negative")
    fee = kalshi_taker_fee(kalshi_price, contracts)
    return _profits(hr_odds, stake, stake_type, contracts, contracts * kalshi_price, fee)


def fill_from_book(
    levels: BookLevels,
    contracts: int,
    fee_rate: float = KALSHI_TAKER_FEE_RATE,
) -> BookFill:
    if contracts < 0:
        raise ValueError("contracts must be non-negative")
    remaining = contracts
    cost = 0.0
    fee = 0.0
    for price, available in levels:
        if remaining == 0:
            break
        whole = int(available)
        if whole <= 0:
            continue
        take = min(remaining, whole)
        cost += take * float(price)
        # Fee rounds up per fill level: conservative for multi-level fills.
        fee += kalshi_taker_fee(float(price), take, fee_rate)
        remaining -= take
    return BookFill(
        contracts=contracts - remaining,
        cost=cost,
        fee=fee,
        exhausted=remaining > 0,
    )


def outcome_profits_from_book(
    hr_odds: float,
    stake: float,
    levels: BookLevels,
    contracts: int,
    stake_type: str = "cash",
) -> HedgeResult:
    _validate_legs(hr_odds, stake, stake_type)
    fill = fill_from_book(levels, contracts)
    return _profits(hr_odds, stake, stake_type, fill.contracts, fill.cost, fill.fee)


def _best_candidate(results: list[HedgeResult], target: float) -> HedgeResult:
    return max(results, key=lambda result: (result.locked_profit, -abs(result.contracts - target)))


def recommend_hedge(
    hr_odds: float,
    stake: float,
    kalshi_price: float,
    stake_type: str = "cash",
) -> HedgeResult:
    target = equal_profit_contracts(hr_odds, stake, stake_type)
    candidates = {max(0, math.floor(target)), max(0, math.ceil(target))}
    return _best_candidate(
        [outcome_profits(hr_odds, stake, kalshi_price, count, stake_type) for count in candidates],
        target,
    )


def recommend_hedge_from_book(
    hr_odds: float,
    stake: float,
    levels: BookLevels,
    stake_type: str = "cash",
) -> HedgeResult:
    target = equal_profit_contracts(hr_odds, stake, stake_type)
    depth = sum(int(count) for _, count in levels if count > 0)
    if depth == 0:
        raise ValueError("Kalshi book has no available contracts")
    candidates = {
        min(depth, max(0, math.floor(target))),
        min(depth, max(0, math.ceil(target))),
    }
    return _best_candidate(
        [outcome_profits_from_book(hr_odds, stake, levels, count, stake_type) for count in candidates],
        target,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Size a Kalshi hedge against a Hard Rock cash or bonus bet."
    )
    parser.add_argument("--hr-odds", required=True, type=float)
    parser.add_argument("--stake", type=float, help="Hard Rock stake (cash) or bonus face value")
    parser.add_argument("--kalshi-price", required=True, type=float)
    parser.add_argument("--stake-type", choices=STAKE_TYPES, default="cash")
    parser.add_argument(
        "--bonus-amount",
        type=float,
        help="deprecated alias for --stake with --stake-type bonus",
    )
    args = parser.parse_args()

    stake = args.stake
    stake_type = args.stake_type
    if args.bonus_amount is not None:
        if stake is not None:
            parser.error("use either --stake or --bonus-amount, not both")
        stake = args.bonus_amount
        stake_type = "bonus"
    if stake is None:
        parser.error("--stake is required")

    result = recommend_hedge(args.hr_odds, stake, args.kalshi_price, stake_type)
    print(f"stake_type={result.stake_type}")
    print(f"contracts={result.contracts}")
    print(f"kalshi_cost=${result.kalshi_cost:.2f}")
    print(f"fee=${result.fee:.2f}")
    print(f"hard_rock_wins_profit=${result.hard_rock_wins_profit:.2f}")
    print(f"kalshi_wins_profit=${result.kalshi_wins_profit:.2f}")
    print(f"locked_profit=${result.locked_profit:.2f}")
    print(f"total_outlay=${result.total_outlay:.2f}")
    if result.total_outlay > 0:
        print(f"locked_pct={result.locked_profit / result.total_outlay:+.2%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
