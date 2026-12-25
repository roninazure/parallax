"""Issue #94: maintain certified NFL team identity through both read-only serializers."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from deploy.publisher import parallax_customer_publisher as publisher
from parallax.public_feed import sanitize_completed_scan

NOW = datetime(2026, 12, 24, 23, 0, tzinfo=timezone.utc)
START = "2026-12-25T01:15:00+00:00"
TITLE = "Who will win in the upcoming football event Houston Texans vs Philadelphia Eagles scheduled for December 25, 2026 at 1:15 AM UTC?"
NAMES = {"HOU": "Houston Texans", "PHI": "Philadelphia Eagles"}


def raw(venue="PMUS", side="YES", team="HOU"):
    market_id = "fixture-pmus-1" if venue == "PMUS" else "KXNFLGAME-26DEC24HOUPHI-HOU"
    return {
        "venue": venue, "market_id": market_id, "market": TITLE,
        "matchup": "HOU at PHI", "game_id": "fixture-game", "side": side,
        "verdict": "BUY", "executable_price": 0.40, "nfl_v1_probability": 0.60,
        "raw_edge": 20.0, "safety_margin": 0.10, "fee": 0.01,
        "net_ev_25": 3.25, "expected_return": 0.13, "liquidity": 100.0,
        "failed_gates": [], "mapping_status": "MAPPED_GAME_WINNER",
        "acquisition_status": "ACQUIRED", "economic_key": f"NFL:fixture-game:{team}",
        "economic_team": team, "selected_team": NAMES.get(team, "Kansas City Chiefs"),
        "updated_at": (NOW - timedelta(seconds=30)).isoformat(),
        "expires_at": (NOW + timedelta(seconds=30)).isoformat(),
        "data_freshness": "FRESH", "status": "CURRENT", "game_start": START,
        "publication_eligible": True, **publisher.FOOTBALL_SCOPE,
    }


def source(row, *, now=NOW):
    payload = {"slate": {"dates": [{"date": "2026-12-24", "games": [{
        "game_id": "fixture-game", "date": "2026-12-24", "away_team": "HOU",
        "home_team": "PHI", "schedule_status": "SCHEDULED", "status": "BUY",
        "start_time": START,
    }]}]}, "summary": {"rows": [row]}}
    return sanitize_completed_scan("nfl", json.dumps(payload), generated_at=now)


class TestNFLSelectedTeam(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "absent.db"

    def customer(self, feed):
        return publisher.build("nfl", feed, self.db, NOW)

    def test_pmus_yes_and_no_and_kalshi_yes_and_no(self):
        # Synthetic, independently certified economic positions. The product
        # never chooses a label by interpreting the side or the ticker.
        for venue, side, team in (
            ("PMUS", "YES", "HOU"), ("PMUS", "NO", "PHI"),
            ("KALSHI", "YES", "HOU"), ("KALSHI", "NO", "PHI"),
        ):
            with self.subTest(venue=venue, side=side):
                feed = source(raw(venue, side, team))
                self.assertEqual(feed["summary"]["buy"], 1)
                self.assertEqual(feed["plays"][0]["selected_team"], NAMES[team])
                customer = self.customer(feed)
                self.assertEqual(customer["summary"]["buy"], 1)
                self.assertEqual(customer["plays"][0]["selected_team"], NAMES[team])
                self.assertEqual(customer["plays"][0]["contract_side"], side)
                self.assertEqual(customer["plays"][0]["market_id"], feed["plays"][0]["market_id"])

    def test_missing_and_invalid_source_identity_never_certified(self):
        for replacement in (None, "", 12, "Kansas City Chiefs", "Philadelphia Eagles"):
            with self.subTest(replacement=replacement):
                row = raw()
                row["selected_team"] = replacement
                feed = source(row)
                self.assertEqual(feed["summary"]["buy"], 0)
                self.assertTrue(all("selected_team" not in p for p in feed["plays"]))

    def test_internally_consistent_but_outside_matchup(self):
        feed = source(raw(team="KC"))
        self.assertEqual(feed["summary"]["buy"], 0)
        self.assertTrue(all("selected_team" not in p for p in feed["plays"]))

    def test_expired_quote_is_watch_without_team_or_price(self):
        feed = source(raw(), now=NOW + timedelta(minutes=1))
        self.assertEqual(feed["summary"]["buy"], 0)
        self.assertEqual(feed["summary"]["watch"], 1)
        self.assertEqual(feed["plays"][0]["action"], "WATCH")
        self.assertNotIn("selected_team", feed["plays"][0])
        self.assertNotIn("price", feed["plays"][0])

    def test_nonbuy_does_not_disclose_identity(self):
        row = raw()
        row.update(verdict="WATCH", publication_eligible=False)
        feed = source(row)
        self.assertEqual(feed["summary"]["buy"], 0)
        self.assertTrue(all("selected_team" not in p for p in feed["plays"]))

    def test_legacy_customer_source_missing_team_never_infers(self):
        feed = source(raw(side="NO", team="PHI"))
        feed["plays"][0].pop("selected_team", None)
        customer = self.customer(feed)
        self.assertEqual(customer["summary"]["buy"], 1)
        self.assertNotIn("selected_team", customer["plays"][0])

    def test_customer_rejects_nonparticipant_blank_and_invalid_team(self):
        for invalid in ("Kansas City Chiefs", "", 5, None):
            with self.subTest(invalid=invalid):
                feed = source(raw())
                feed["plays"][0]["selected_team"] = invalid
                customer = self.customer(feed)
                self.assertEqual(customer["summary"]["buy"], 1)
                self.assertNotIn("selected_team", customer["plays"][0])

    def test_unmatched_market_and_conflicting_display_do_not_forward_team(self):
        for key, value in (("market_title", "unmatched title"), ("matchup", "KC at NYG")):
            with self.subTest(key=key):
                feed = source(raw())
                feed["plays"][0][key] = value
                customer = self.customer(feed)
                self.assertEqual(customer["summary"]["buy"], 1)
                self.assertNotIn("selected_team", customer["plays"][0])

    def test_complete_cfb_customer_metadata_is_preserved(self):
        play = {"action": "BUY", "publication_eligible": True, "sport": "CFB",
                "venue": "PMUS", "market_id": "fixture-cfb", "contract_side": "YES",
                "matchup": "San Diego State at UNLV", "resolution_time": START,
                "selected_team": "UNLV", "price": 0.28, "model_probability": 0.57,
                "edge_pp": 29.0, **publisher.FOOTBALL_SCOPE}
        feed = {"plays": [play], "summary": {"buy": 1}, "generated_at": NOW.isoformat()}
        result = publisher.build("cfb", feed, self.db, NOW)
        self.assertEqual(result["plays"][0], {
            "sport": "CFB", "venue": "POLYMARKET", "market_id": "fixture-cfb",
            "contract_side": "YES", "matchup": "San Diego State at UNLV",
            "start_time": START, "selected_team": "UNLV", "price": 0.28,
            "model_probability": 0.57, "edge_pp": 29.0, **publisher.FOOTBALL_SCOPE,
        })

    def test_existing_fee_scope_safeguard_is_unchanged(self):
        feed = source(raw())
        del feed["plays"][0]["account_specific_costs"]
        with self.assertRaisesRegex(ValueError, "fee certificate"):
            self.customer(feed)

if __name__ == "__main__":
    unittest.main()
