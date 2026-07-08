from __future__ import annotations

import unittest

from matching import match_game


SPORT_CFG = {
    "kalshi_series": "KXTEST",
    "teams": {"Team A": "TA", "Team B": "TB", "Team C": "TC"},
}


def kalshi_market(suffix: str, event_token: str = "26JUL132040TATB") -> dict:
    return {
        "ticker": f"KXTEST-{event_token}-{suffix}",
        "event_ticker": f"KXTEST-{event_token}",
    }


def odds_event(**overrides) -> dict:
    event = {
        "id": "evt-1",
        "commence_time": "2026-07-14T00:40:00Z",
        "away_team": "Team A",
        "home_team": "Team B",
    }
    event.update(overrides)
    return event


class MatchGameTests(unittest.TestCase):
    def test_two_market_event_maps_each_team_to_its_yes_side(self):
        markets = [kalshi_market("TA"), kalshi_market("TB")]

        matched, reason = match_game(odds_event(), markets, SPORT_CFG)

        self.assertIsNone(reason)
        self.assertEqual(matched.kalshi_event_ticker, "KXTEST-26JUL132040TATB")
        self.assertEqual(matched.side_markets["Team A"], ("KXTEST-26JUL132040TATB-TA", "yes"))
        self.assertEqual(matched.side_markets["Team B"], ("KXTEST-26JUL132040TATB-TB", "yes"))

    def test_single_market_event_maps_unlisted_team_to_no_side(self):
        markets = [kalshi_market("TB")]

        matched, reason = match_game(odds_event(), markets, SPORT_CFG)

        self.assertIsNone(reason)
        self.assertEqual(matched.side_markets["Team B"], ("KXTEST-26JUL132040TATB-TB", "yes"))
        self.assertEqual(matched.side_markets["Team A"], ("KXTEST-26JUL132040TATB-TB", "no"))

    def test_time_window_excludes_other_games_of_the_same_series(self):
        # ticker time is US Eastern: 26JUL13 20:40 ET == 2026-07-14T00:40Z (EDT)
        matched, reason = match_game(odds_event(), [kalshi_market("TA"), kalshi_market("TB")], SPORT_CFG)
        self.assertIsNone(reason)

        # same matchup, next day of the series: outside the +/-2h window
        series_games = [
            kalshi_market("TA"),
            kalshi_market("TB"),
            kalshi_market("TA", "26JUL141040TATB"),
            kalshi_market("TB", "26JUL141040TATB"),
        ]
        matched, reason = match_game(odds_event(), series_games, SPORT_CFG)
        self.assertIsNone(reason)
        self.assertEqual(matched.kalshi_event_ticker, "KXTEST-26JUL132040TATB")

    def test_standard_time_offset_also_matches(self):
        # 26JUL13 19:40 interpreted as EST (UTC-5) hits 00:40Z exactly
        markets = [kalshi_market("TA", "26JUL131940TATB"), kalshi_market("TB", "26JUL131940TATB")]

        matched, reason = match_game(odds_event(), markets, SPORT_CFG)

        self.assertIsNone(reason)
        self.assertEqual(matched.kalshi_event_ticker, "KXTEST-26JUL131940TATB")

    def test_pair_must_match_exactly_not_by_suffix(self):
        # a different away team whose pair happens to end with the same codes
        markets = [kalshi_market("TB", "26JUL132040TCTB")]

        matched, reason = match_game(odds_event(), markets, SPORT_CFG)

        self.assertIsNone(matched)
        self.assertEqual(reason, "no_matching_event")

    def test_single_market_with_foreign_suffix_is_rejected(self):
        # lone market whose suffix matches neither team must not map both
        # teams to "no" (a contradictory hedge direction)
        markets = [kalshi_market("TC")]

        matched, reason = match_game(odds_event(), markets, SPORT_CFG)

        self.assertIsNone(matched)
        self.assertEqual(reason, "missing_side_market:TA")

    def test_unmapped_team_is_reported(self):
        matched, reason = match_game(
            odds_event(away_team="Mystery Nine"), [kalshi_market("TA")], SPORT_CFG
        )

        self.assertIsNone(matched)
        self.assertEqual(reason, "unmapped_team:Mystery Nine")

    def test_ambiguous_events_within_window_are_rejected(self):
        # two events for the same matchup within the window (doubleheader-like)
        markets = [
            kalshi_market("TA", "26JUL132040TATB"),
            kalshi_market("TA", "26JUL132140TATB"),
        ]

        matched, reason = match_game(odds_event(), markets, SPORT_CFG)

        self.assertIsNone(matched)
        self.assertTrue(reason.startswith("ambiguous_event"))

    def test_two_markets_missing_expected_side_is_rejected(self):
        markets = [kalshi_market("TB"), kalshi_market("TC")]

        matched, reason = match_game(odds_event(), markets, SPORT_CFG)

        self.assertIsNone(matched)
        self.assertEqual(reason, "missing_side_market:TA")


DATE_SPORT_CFG = {**SPORT_CFG, "token_format": "date"}


class DateTokenMatchTests(unittest.TestCase):
    """One-game-per-day series (KXWNBAGAME/KXNFLGAME/KXCFLGAME) use
    date-only tokens: YYMONDD + away + home, no HHMM component."""

    def test_date_token_matches_eastern_calendar_date(self):
        # 2026-07-14T00:40Z is still 26JUL13 in US Eastern (EDT, UTC-4)
        markets = [
            kalshi_market("TA", "26JUL13TATB"),
            kalshi_market("TB", "26JUL13TATB"),
        ]

        matched, reason = match_game(odds_event(), markets, DATE_SPORT_CFG)

        self.assertIsNone(reason)
        self.assertEqual(matched.kalshi_event_ticker, "KXTEST-26JUL13TATB")
        self.assertEqual(matched.side_markets["Team A"], ("KXTEST-26JUL13TATB-TA", "yes"))

    def test_date_token_rejects_other_days_of_the_series(self):
        markets = [
            kalshi_market("TA", "26JUL13TATB"),
            kalshi_market("TB", "26JUL13TATB"),
            kalshi_market("TA", "26JUL15TATB"),
            kalshi_market("TB", "26JUL15TATB"),
        ]

        matched, reason = match_game(odds_event(), markets, DATE_SPORT_CFG)

        self.assertIsNone(reason)
        self.assertEqual(matched.kalshi_event_ticker, "KXTEST-26JUL13TATB")

    def test_date_token_wrong_date_is_no_match(self):
        markets = [kalshi_market("TA", "26JUL20TATB"), kalshi_market("TB", "26JUL20TATB")]

        matched, reason = match_game(odds_event(), markets, DATE_SPORT_CFG)

        self.assertIsNone(matched)
        self.assertEqual(reason, "no_matching_event")

    def test_datetime_token_does_not_match_under_date_format(self):
        # an 11-char datetime token's pair slice is wrong for a date-format
        # sport: fail closed rather than trade the wrong event
        markets = [kalshi_market("TA"), kalshi_market("TB")]

        matched, reason = match_game(odds_event(), markets, DATE_SPORT_CFG)

        self.assertIsNone(matched)
        self.assertEqual(reason, "no_matching_event")


if __name__ == "__main__":
    unittest.main()
