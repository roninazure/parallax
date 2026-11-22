"""Football fee gates must not infer account or exchange fee terms."""

from datetime import timedelta

from parallax.demo import demo_inputs
from parallax.engine import qualify
from parallax.fees import REVIEW_EXPIRES, attach_fees
from parallax.models import Side, timestamp


def test_expired_pmus_review_does_not_revive_football_buy():
    now = timestamp(REVIEW_EXPIRES) + timedelta(days=5)
    markets, _ = demo_inputs(now)
    market = attach_fees(markets[0], now)
    play = qualify(market, Side.YES, now=now)
    assert market.mechanics.fee_rate is None
    assert market.mechanics.fee_status == "UNVERIFIED"
    assert "fees_unknown" in play.verdict.failed_gates
    assert play.fees_estimate is None


def test_fee_metadata_override_and_expiry_remain_fail_closed():
    now = timestamp(REVIEW_EXPIRES) - timedelta(minutes=1)
    markets, _ = demo_inputs(now)
    market = markets[1]
    event = {"event_ticker": market.event, "series_ticker": "KXNFLGAME"}
    series = {"ticker": "KXNFLGAME", "fee_type": "quadratic", "fee_multiplier": 1}
    assert attach_fees(market, now, event={**event, "fee_type_override": "unknown"}, series=series).mechanics.fee_rate is None
    assert attach_fees(market, timestamp(REVIEW_EXPIRES), event=event, series=series).mechanics.fee_rate is None
