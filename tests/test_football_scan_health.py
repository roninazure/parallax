"""The fallback notification is factual, complete, and inert."""

import json
import pytest

from parallax.alerts import AlertConfig, DeliveryResult
from parallax.football_scan_health import (
    draft_football_scan_health_notification, draft_league_notification,
    publish_league_notification,
)


def _scan(league, verdicts):
    rows = [
        {"game_id": f"{league}-game-{index // 2}", "verdict": verdict}
        for index, verdict in enumerate(verdicts)
    ]
    result = {"read_only": True, "prospective_captured": len(rows)}
    result["summary"] = {"rows": rows} if league == "NFL" else None
    if league == "CFB":
        result["rows"] = rows
    return result


def test_draft_reports_both_completed_scans_without_actionable_claim():
    draft = draft_football_scan_health_notification(
        _scan("NFL", ["WATCH", "PASS", "BUY", "PASS"]),
        _scan("CFB", ["WATCH", "PASS"]),
        nfl_completed_at="2026-11-21T01:50:32Z",
        cfb_completed_at="2026-11-21T01:39:47Z",
    )
    assert draft["priority"] == "NORMAL"
    assert "NFL: completed" in draft["message"]
    assert "evaluated games 2; evaluated sides 4; BUY 1, WATCH 1, PASS 2" in draft["message"]
    assert "evaluated games 1; evaluated sides 2; BUY 0, WATCH 1, PASS 1" in draft["message"]
    assert "not actionable alerts or trade instructions" in draft["message"]


def test_draft_rejects_truncated_or_unverified_scan_data():
    nfl = _scan("NFL", ["WATCH", "PASS"])
    cfb = _scan("CFB", ["PASS"])
    cfb["prospective_captured"] = 2
    with pytest.raises(ValueError, match="incomplete"):
        draft_football_scan_health_notification(
            nfl, cfb,
            nfl_completed_at="2026-11-21T01:50:32Z",
            cfb_completed_at="2026-11-21T01:39:47Z",
        )
    cfb["prospective_captured"] = 1
    nfl["read_only"] = False
    with pytest.raises(ValueError, match="completed scan"):
        draft_football_scan_health_notification(
            nfl, cfb,
            nfl_completed_at="2026-11-21T01:50:32Z",
            cfb_completed_at="2026-11-21T01:39:47Z",
        )


def test_nfl_unscored_discovery_rows_do_not_count_as_evaluations():
    nfl = _scan("NFL", ["WATCH", "PASS"])
    nfl["summary"]["rows"].append({"game_id": "NFL-other", "status": "DISCOVERED"})
    draft = draft_football_scan_health_notification(
        nfl, _scan("CFB", []),
        nfl_completed_at="2026-11-21T01:50:32Z",
        cfb_completed_at="2026-11-21T01:39:47Z",
    )
    assert "NFL: completed" in draft["message"]
    assert "evaluated games 1; evaluated sides 2" in draft["message"]


def test_league_notice_explicitly_fee_blocked_and_non_actionable():
    notice = draft_league_notification(
        "CFB", _scan("CFB", ["WATCH", "PASS"]),
        completed_at="2026-11-21T01:39:47Z", state="RUNNING",
    )
    assert "RESEARCH ONLY — NOT AN ACTIONABLE BUY" in notice["message"]
    assert "fee-blocked" in notice["message"]
    assert "WATCH 1" in notice["message"]


def test_publish_is_persistently_capped_per_league(tmp_path):
    sent = []
    class Transport:
        def post_json(self, url, payload):
            sent.append(payload)
            return DeliveryResult("SENT", http_status=200)
    args = dict(completed_at="2026-11-21T01:39:47Z", state="RUNNING", state_dir=tmp_path,
                config=AlertConfig(mode="ntfy", ntfy_topic="test", ntfy_server="https://example.test"),
                transport=Transport())
    assert publish_league_notification("CFB", _scan("CFB", ["WATCH"]), **args) == ("SENT", 200)
    assert publish_league_notification("CFB", _scan("CFB", ["WATCH"]), **args) == ("DEDUPLICATED", None)
    assert len(sent) == 1


@pytest.mark.parametrize("sequence", [("CFB", "NFL", "CFB"), ("NFL", "CFB", "NFL")])
def test_cross_league_notification_state_keeps_both_cooldowns(tmp_path, sequence):
    sent = []

    class Transport:
        def post_json(self, url, payload):
            sent.append(payload["title"])
            return DeliveryResult("SENT", http_status=200)

    config = AlertConfig(mode="ntfy", ntfy_topic="local-test", ntfy_server="https://example.invalid")
    outcomes = [
        publish_league_notification(
            league, _scan(league, ["WATCH"]), completed_at="2026-11-22T00:00:00Z",
            state="RUNNING", state_dir=tmp_path, config=config, transport=Transport(),
        )[0]
        for league in sequence
    ]
    assert outcomes == ["SENT", "SENT", "DEDUPLICATED"]
    assert len(sent) == 2
    assert set(json.loads((tmp_path / "football_info_notifications.json").read_text())) == {"NFL", "CFB"}


@pytest.mark.parametrize("league", ["NFL", "CFB"])
def test_same_league_repeat_remains_suppressed(tmp_path, league):
    sent = []

    class Transport:
        def post_json(self, url, payload):
            sent.append(payload)
            return DeliveryResult("SENT", http_status=200)

    config = AlertConfig(mode="ntfy", ntfy_topic="local-test", ntfy_server="https://example.invalid")
    outcomes = [
        publish_league_notification(
            league, _scan(league, ["WATCH"]), completed_at="2026-11-22T00:00:00Z",
            state="RUNNING", state_dir=tmp_path, config=config, transport=Transport(),
        )[0]
        for _ in range(3)
    ]
    assert outcomes == ["SENT", "DEDUPLICATED", "DEDUPLICATED"]
    assert len(sent) == 1


def test_watch_matchup_requires_current_unexpired_data():
    scan = _scan("CFB", ["WATCH", "WATCH"])
    scan["rows"][0].update(matchup="Georgia at Alabama", status="CURRENT", data_freshness="FRESH",
                            updated_at="2026-11-21T01:39:30Z", expires_at="2026-11-21T02:00:00Z",
                            game_start="2026-11-22T02:00:00Z")
    scan["rows"][1].update(matchup="Expired at Stale", status="CURRENT", data_freshness="FRESH",
                            updated_at="2026-11-20T01:30:00Z", expires_at="2026-11-20T02:00:00Z",
                            game_start="2026-11-22T02:00:00Z")
    notice = draft_league_notification("CFB", scan, completed_at="2026-11-21T01:39:47Z", state="RUNNING")
    assert "Georgia at Alabama" in notice["message"]
    assert "Expired at Stale" not in notice["message"]
