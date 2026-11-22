"""Replay saved scanner rows through the non-actionable football status path."""

from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
from types import SimpleNamespace

from parallax.alerts import AlertConfig, DeliveryResult
from parallax.football_scan_health import draft_league_notification, publish_league_notification, _utc_timestamp
from parallax.models import Action


SAVED = json.loads((Path(__file__).parent / "fixtures/football_research_saved_20261121.json").read_text())


def _scan(league, row):
    result = {"read_only": True, "prospective_captured": 1}
    if league == "NFL":
        result["summary"] = {"rows": [row]}
    else:
        result["rows"] = [row]
    return result


def _completed(row):
    return (_utc_timestamp(row["updated_at"]) + timedelta(seconds=1)).isoformat()


def test_saved_nfl_and_cfb_rows_produce_research_candidates_without_net_claims():
    for league, key in (("NFL", "nfl_pmus_watch"), ("CFB", "cfb_pmus_watch")):
        row = deepcopy(SAVED[key])
        notice = draft_league_notification(league, _scan(league, row), completed_at=_completed(row), state="RUNNING")
        message = notice["message"]
        assert "RESEARCH ONLY — NOT AN ACTIONABLE BUY" in message
        assert "RESEARCH CANDIDATE — exchange-fee screen only" in message
        assert "0.095" in message and "0.0695" in message
        assert "70% rebate through Dec 31 excluded" in message and "account costs UNKNOWN" in message
        assert "Kalshi is excluded" in message and "docs.polymarket.us/fees" in message
        assert "no executable or all-in net-profit claim" in message
        assert "net EV" not in message and "expected return" not in message
        assert row["publication_eligible"] is False


def test_saved_unknown_kalshi_overrides_and_stale_or_incomplete_rows_are_excluded():
    kalshi = deepcopy(SAVED["nfl_kalshi_watch"])
    notice = draft_league_notification("NFL", _scan("NFL", kalshi), completed_at=_completed(kalshi), state="DEGRADED")
    assert "RESEARCH CANDIDATE" not in notice["message"]
    pmus = deepcopy(SAVED["nfl_pmus_watch"])
    for mutation in (
        {"expires_at": pmus["updated_at"]},
        {"data_freshness": "STALE"},
        {"executable_price": None},
        {"raw_edge": 0.01},
        {"failed_gates": ["fees_unknown", "risk_reward", "liquidity"]},
        {"publication_eligible": True},
    ):
        row = {**pmus, **mutation}
        notice = draft_league_notification("NFL", _scan("NFL", row), completed_at=_completed(pmus), state="RUNNING")
        assert "RESEARCH CANDIDATE" not in notice["message"]


def test_research_screen_uses_app_ceiling_without_api_rebate():
    row = deepcopy(SAVED["nfl_pmus_watch"])
    row["executable_price"] = 0.5
    row["raw_edge"] = 2.5  # above API-only fee, below conservative 0.095 plus cent ceiling
    notice = draft_league_notification("NFL", _scan("NFL", row), completed_at=_completed(row), state="RUNNING")
    assert "RESEARCH CANDIDATE" not in notice["message"]


def test_research_fee_review_expires_without_changing_scan_status():
    row = deepcopy(SAVED["nfl_pmus_watch"])
    row["updated_at"] = "2026-11-28T05:00:01Z"
    row["expires_at"] = "2026-11-28T05:01:01Z"
    row["game_start"] = "2026-11-29T18:00:00Z"
    notice = draft_league_notification("NFL", _scan("NFL", row), completed_at=_completed(row), state="RUNNING")
    assert "RESEARCH CANDIDATE" not in notice["message"]
    assert "Scanner RUNNING" in notice["message"]


def test_saved_account_uncertified_cfb_candidate_cannot_dispatch_buy():
    from scripts import cfb_live_scan

    row = SAVED["cfb_pmus_watch"]
    assert row["publication_eligible"] is False
    dispatcher = SimpleNamespace(dispatch=lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("BUY dispatch called")))
    play = SimpleNamespace(suggested_action=Action.BUY)
    result = cfb_live_scan._dispatch_eligible_buy_alert(
        dispatcher, play, object(), object(), _utc_timestamp(row["updated_at"]),
        publication_eligible=row["publication_eligible"], economic_key="saved-cfb", selected_team="saved",
    )
    assert result is None


def test_research_candidate_uses_existing_capped_info_transport(tmp_path):
    row = deepcopy(SAVED["nfl_pmus_watch"])
    delivered = []

    class FakeTransport:
        def post_json(self, url, payload):
            delivered.append(payload)
            return DeliveryResult("SENT", http_status=200)

    args = dict(
        completed_at=_completed(row), state="RUNNING", state_dir=tmp_path,
        config=AlertConfig(mode="ntfy", ntfy_topic="test-only", ntfy_server="https://example.test"),
        transport=FakeTransport(),
    )
    assert publish_league_notification("NFL", _scan("NFL", row), **args) == ("SENT", 200)
    another_research_row = {**row, "selected_team": "Other current research side"}
    second_args = {**args, "completed_at": (_utc_timestamp(args["completed_at"]) + timedelta(seconds=1)).isoformat()}
    assert publish_league_notification("NFL", _scan("NFL", another_research_row), **second_args) == ("DEDUPLICATED", None)
    assert len(delivered) == 1
    assert delivered[0]["title"] == "PARALLAX NFL research scan"
    assert "RESEARCH CANDIDATE" in delivered[0]["message"]
