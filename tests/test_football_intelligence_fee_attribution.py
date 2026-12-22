"""Offline boundary regression: fee failures belong to source rows, not venues globally."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from deploy.publisher.parallax_customer_publisher import intelligence_snapshot


@pytest.mark.parametrize("lane", ["cfb", "nfl"])
@pytest.mark.parametrize("blocked_venue", ["PMUS", "KALSHI"])
def test_intelligence_preserves_row_fee_gate_without_cross_venue_contamination(
    tmp_path, lane, blocked_venue
):
    now = datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc)
    source_at = now - timedelta(seconds=30)
    plays = []
    for venue in ("PMUS", "KALSHI"):
        gates = ["fees_unknown", "risk_reward"] if venue == blocked_venue else ["risk_reward"]
        plays.append({
            "sport": lane.upper(), "venue": venue, "market_id": f"synthetic-{venue}",
            "action": "WATCH", "contract_side": "YES", "failed_gates": gates,
            "resolution_time": (now + timedelta(hours=1)).isoformat(),
        })
    source = {
        "schema_version": "parallax.public.v1", "lane": lane.upper(), "read_only": True,
        "generated_at": source_at.isoformat(), "summary": {"buy": 0, "watch": 2, "pass": 0},
        "plays": plays,
    }
    path = tmp_path / f"{lane}.json"
    path.write_text(json.dumps(source), encoding="utf-8")
    original = path.read_bytes()

    result = intelligence_snapshot(lane, tmp_path, now)

    assert result["state"] == "LIVE"
    assert result["source_feed_generated_at"] == source_at.isoformat()
    assert result["fees_status"] == "UNCERTIFIED"  # Aggregate is not a row-level fee failure.
    assert result["summary"]["buy"] == 0
    assert result["summary"]["research_candidates"] == 2
    candidates = {row["venue"]: row for row in result["research_candidates"]}
    for play in plays:
        candidate = candidates[play["venue"]]
        assert candidate["failed_gates"] == play["failed_gates"]
        assert candidate["fees_status"] == (
            "UNCERTIFIED" if play["venue"] == blocked_venue else "NOT_BUY_CERTIFIED"
        )
        assert candidate["label"] == "RESEARCH ONLY — NOT A BUY"
    assert path.read_bytes() == original
