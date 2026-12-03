"""Published KXNFLGAME fees support model recommendations, not account returns."""

from dataclasses import replace
from datetime import timedelta

import pytest

from parallax.demo import demo_inputs
from parallax.engine import qualify
from parallax.fees import KALSHI_NFL_REVIEWED_AT, KALSHI_NFL_REVIEW_EXPIRES, attach_fees
from parallax.models import Action, Side, timestamp
from parallax.nfl import MODEL_VERSION
from parallax.normalization import rules_digest


def _market_and_evidence(now, fair):
    markets, evidence_by_market = demo_inputs(now)
    original = markets[1]
    ticker = "KXNFLGAME-26NOV29CINKC-KC"
    event = "KXNFLGAME-26NOV29CINKC"
    market = replace(
        original,
        venue_market_id=ticker,
        slug=ticker,
        event=event,
        category="NFL",
        demo=False,
        yes_bid=0.39,
        yes_ask=0.40,
        no_bid=0.39,
        no_ask=0.40,
        executable_depth={"YES": ((0.40, 200),), "NO": ((0.40, 200),)},
        original_metadata={"market": {"ticker": ticker, "event_ticker": event}},
    )
    original_evidence = evidence_by_market[(original.venue, original.venue_market_id)]
    evidence = replace(
        original_evidence,
        market_id=ticker,
        fair_probability=fair,
        model_version=MODEL_VERSION,
        rules_digest=rules_digest(market),
        validation_reference="NFL frozen validation",
        demo=False,
    )
    return market, evidence


@pytest.mark.parametrize("fair,side", [(0.75, Side.YES), (0.25, Side.NO)])
def test_kalshi_nfl_buy_side_uses_published_exchange_fee(fair, side):
    now = timestamp(KALSHI_NFL_REVIEWED_AT) + timedelta(minutes=1)
    market, evidence = _market_and_evidence(now, fair)
    screened = attach_fees(market, now, football=True)
    play = qualify(screened, side, evidence, now=now)
    assert screened.mechanics.fee_rate == 0.07
    assert screened.mechanics.fee_status == "EXCHANGE_ONLY_ACCOUNT_UNKNOWN"
    assert screened.original_metadata["fee_provenance"]["effective_multiplier"] == 1
    assert play.suggested_action == Action.BUY
    assert not play.verdict.failed_gates
    assert play.fees_estimate == pytest.approx(1.05)
    assert play.expected_return > 0.05


def test_kalshi_nfl_fee_scope_override_and_expiry_fail_closed():
    now = timestamp(KALSHI_NFL_REVIEWED_AT) + timedelta(minutes=1)
    market, evidence = _market_and_evidence(now, 0.75)
    raw = market.original_metadata["market"]
    for changed in (
        replace(market, original_metadata={"market": {**raw, "fee_multiplier_override": 2}}),
        replace(market, original_metadata={"market": {**raw, "event_ticker": "WRONG"}}),
        replace(market, venue_market_id="KXOTHER-26NOV29CINKC-KC"),
    ):
        screened = attach_fees(changed, now, football=True)
        assert screened.mechanics.fee_rate is None
        assert "fees_unknown" in qualify(screened, Side.YES, evidence, now=now).verdict.failed_gates
    expired = timestamp(KALSHI_NFL_REVIEW_EXPIRES)
    refreshed = replace(market, data_timestamp=expired.isoformat())
    screened = attach_fees(refreshed, expired, football=True)
    assert screened.mechanics.fee_rate is None
