"""PMUS football recommendations use exchange fees without claiming account returns."""

from dataclasses import replace
from datetime import timedelta

from parallax.demo import demo_inputs
from parallax.engine import qualify
from parallax.fees import (
    PMUS_FOOTBALL_REVIEWED_AT,
    PMUS_FOOTBALL_REVIEW_EXPIRES,
    PMUS_STANDARD_EFFECTIVE,
    attach_fees,
)
from parallax.models import Side, Venue, timestamp


def test_pmus_standard_ceiling_is_exchange_only_and_expires():
    now = timestamp(PMUS_FOOTBALL_REVIEWED_AT) + timedelta(minutes=1)
    market = demo_inputs(now)[0][0]
    screened = attach_fees(market, now, football=True)
    assert screened.venue == Venue.POLYMARKET
    assert screened.mechanics.fee_rate == 0.11
    assert screened.mechanics.fee_status == "EXCHANGE_ONLY_ACCOUNT_UNKNOWN"
    assert screened.original_metadata["fee_provenance"]["effective_at"] == PMUS_STANDARD_EFFECTIVE
    assert screened.original_metadata["fee_provenance"]["api_promotion_applied"] is False
    assert "UNKNOWN" in screened.original_metadata["fee_provenance"]["account_costs"]
    assert attach_fees(market, timestamp(PMUS_FOOTBALL_REVIEW_EXPIRES), football=True).mechanics.fee_rate is None


def test_exchange_only_status_cannot_bypass_rate_or_expiry():
    now = timestamp(PMUS_FOOTBALL_REVIEWED_AT) + timedelta(minutes=1)
    market = attach_fees(demo_inputs(now)[0][0], now, football=True)
    assert "fees_unknown" not in qualify(market, Side.YES, now=now).verdict.failed_gates
    assert "fees_unknown" in qualify(
        replace(market, mechanics=replace(market.mechanics, fee_rate=None)), Side.YES, now=now
    ).verdict.failed_gates
    assert "fees_unknown" in qualify(
        replace(market, mechanics=replace(market.mechanics, fee_valid_until=now.isoformat())), Side.YES, now=now
    ).verdict.failed_gates
    assert "fees_unknown" in qualify(
        replace(market, original_metadata={}), Side.YES, now=now
    ).verdict.failed_gates


def test_pmus_contract_override_blocks_standard_fee():
    now = timestamp(PMUS_FOOTBALL_REVIEWED_AT) + timedelta(minutes=1)
    market = demo_inputs(now)[0][0]
    for raw in ({"feeCoefficient": 0.12}, {"feeCoefficient": False},
                {"feeCoefficient": "bad"}, {"fee_override": 0}):
        changed = replace(market, original_metadata={"market": raw})
        assert attach_fees(changed, now, football=True).mechanics.fee_rate is None
