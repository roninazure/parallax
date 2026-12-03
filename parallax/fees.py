"""Read-only, explicitly expiring venue fee review. No promotions or rebates."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
import logging

from .models import NormalizedMarket, Venue, timestamp
from .normalization import number

PMUS_SCHEDULE = "https://docs.polymarket.us/fees"
KALSHI_SCHEDULE = "https://kalshi.com/docs/kalshi-fee-schedule.pdf"
KALSHI_ROUNDING = "https://docs.kalshi.com/getting_started/fee_rounding"
# Fixed review window: refreshing books must not renew a static policy review.
REVIEWED_AT = "2026-10-16T04:39:00+00:00"
REVIEW_EXPIRES = "2026-11-15T04:39:00+00:00"
PMUS_FOOTBALL_REVIEWED_AT = "2026-12-02T23:03:00+00:00"
PMUS_FOOTBALL_REVIEW_EXPIRES = "2026-12-09T23:03:00+00:00"
KALSHI_NFL_REVIEWED_AT = "2026-12-02T23:03:00+00:00"
KALSHI_NFL_REVIEW_EXPIRES = "2026-12-09T23:03:00+00:00"
PMUS_STANDARD_EFFECTIVE = "2026-11-26T02:45:00+00:00"
REVIEW_WARNING_LEAD = timedelta(days=14)
_expiry_warning_emitted = False
logger = logging.getLogger(__name__)


def _pmus_standard_fee_supported(market):
    raw = market.original_metadata.get("market", {})
    if not isinstance(raw, dict):
        return False
    for name, value in raw.items():
        if "fee" not in name.casefold() or value is None:
            continue
        if name != "feeCoefficient" or isinstance(value, bool):
            return False
        if number(value) not in (0.0695, 0.09, 0.10, 0.11):
            return False
    return True


def attach_fees(market: NormalizedMarket, now: datetime, *, event=None, series=None, football=False):
    global _expiry_warning_emitted
    pmus_football = football and market.venue == Venue.POLYMARKET
    kalshi_nfl = football and market.venue == Venue.KALSHI and market.venue_market_id.startswith("KXNFLGAME-")
    review_at = PMUS_FOOTBALL_REVIEWED_AT if pmus_football else KALSHI_NFL_REVIEWED_AT if kalshi_nfl else REVIEWED_AT
    review_expires = PMUS_FOOTBALL_REVIEW_EXPIRES if pmus_football else KALSHI_NFL_REVIEW_EXPIRES if kalshi_nfl else REVIEW_EXPIRES
    expires = timestamp(review_expires)
    if (
        expires is not None
        and not _expiry_warning_emitted
        and expires - (timedelta(days=2) if pmus_football or kalshi_nfl else REVIEW_WARNING_LEAD) <= now < expires
    ):
        logger.warning(
            "PARALLAX fee policy review expires at %s; renew documented venue evidence before expiry",
            review_expires,
        )
        _expiry_warning_emitted = True
    source = PMUS_SCHEDULE if market.venue == Venue.POLYMARKET else KALSHI_SCHEDULE
    proof = {
        "schedule": source,
        "reviewed_at": review_at,
        "review_expires": review_expires,
        "event": event,
        "series": series,
        "scope": "taker entry, hold to binary settlement; no rebates or funding charges",
        "verification_timestamp": review_at,
    }
    mechanics = replace(
        market.mechanics,
        fee_rate=None,
        fee_source=source,
        fee_status="UNVERIFIED",
        fee_observed_at=now.isoformat(),
        fee_valid_until=None,
        fee_buffer_per_contract=0,
    )
    reviewed, expires = timestamp(review_at), timestamp(review_expires)
    assert reviewed and expires
    reason = "Fee policy review expired or not yet effective"
    if reviewed <= now < expires:
        if market.venue == Venue.POLYMARKET:
            proof["effective_at"] = PMUS_STANDARD_EFFECTIVE if pmus_football else "2026-10-07T10:00:00-04:00"
            proof["market_scope"] = "Standard straight football markets" if pmus_football else "Standard Polymarket US markets; Table Tennis has theta 0.10 and remains unverified"
            if pmus_football:
                proof["account_costs"] = "UNKNOWN: intermediary and account charges are not bounded"
                proof["api_promotion_applied"] = False
            else:
                proof["maker_rebate_coefficient"] = -0.0125
            scope_text = " ".join(
                str(value or "")
                for value in (
                    market.category,
                    market.title,
                    market.description,
                    market.event_title,
                )
            ).casefold()
            if pmus_football and now < timestamp(PMUS_STANDARD_EFFECTIVE):
                reason = "November 25 standard schedule not yet effective"
            elif pmus_football and not _pmus_standard_fee_supported(market):
                reason = "Unsupported contract fee coefficient or fee override"
            elif "table tennis" in scope_text or (pmus_football and "combo" in scope_text):
                reason = (
                    "Market-specific fee curve is not enabled"
                    if pmus_football
                    else "Table Tennis uses theta 0.10; market-specific fee model is not enabled"
                )
            else:
                mechanics = replace(
                    mechanics,
                    fee_rate=0.11 if pmus_football else 0.0695,
                    fee_rounding="HALF_EVEN",
                    fee_status="EXCHANGE_ONLY_ACCOUNT_UNKNOWN" if pmus_football else "VERIFIED_UPPER_BOUND",
                    fee_valid_until=expires.isoformat(),
                )
                reason = "Standard straight app-tier ceiling 0.11; no rebates; account costs unknown" if pmus_football else "Standard taker theta 0.0695; half-even cumulative order cap; maker rebate recorded separately"
        elif kalshi_nfl:
            raw = market.original_metadata.get("market", {})
            observed = timestamp(market.data_timestamp)
            bound = (
                isinstance(raw, dict)
                and raw.get("ticker") == market.venue_market_id
                and raw.get("event_ticker") == market.event
                and market.event.startswith("KXNFLGAME-")
                and market.venue_market_id.startswith(f"{market.event}-")
                and observed is not None
                and 0 <= (now - observed).total_seconds() < 60
            )
            overrides = [
                key for key, value in raw.items()
                if key.startswith("fee_") and value is not None
            ] if isinstance(raw, dict) else []
            if not bound:
                reason = "KXNFLGAME market identity mismatched or stale"
            elif overrides:
                reason = "Market-specific fee fields require separate verification"
            else:
                assert observed is not None
                mechanics = replace(
                    mechanics,
                    fee_rate=0.07,
                    fee_rounding="KALSHI_BALANCE",
                    fee_status="EXCHANGE_ONLY_ACCOUNT_UNKNOWN",
                    fee_valid_until=min(expires, observed + timedelta(seconds=60)).isoformat(),
                    fee_balance_precision=0.01,
                )
                proof.update({
                    "verified_series": "KXNFLGAME",
                    "schedule_effective_at": "2026-07-07",
                    "effective_multiplier": 1,
                    "rounding_source": KALSHI_ROUNDING,
                    "account_precision": "Unknown account: conservative $0.01 alignment",
                    "account_costs": "UNKNOWN: intermediary and account charges are not bounded",
                    "estimate_kind": "Published exchange taker schedule; conservative balance rounding; no rebates",
                })
                reason = "Published KXNFLGAME taker multiplier 1; no market-specific fee fields observed"
        elif (
            event
            and series
            and event.get("event_ticker") == market.event
            and market.event
            and series.get("ticker")
            in {"KXMLBGAME", "KXNFLGAME", "KXNCAAF", "KXCFB"}
            and event.get("series_ticker") == series.get("ticker")
        ):
            kind = event.get("fee_type_override")
            if kind is None:
                kind = series.get("fee_type")
            multiplier = event.get("fee_multiplier_override")
            if multiplier is None:
                multiplier = series.get("fee_multiplier")
            multiplier = None if isinstance(multiplier, bool) else number(multiplier)
            reason = "Unsupported fee type or missing/invalid multiplier"
            raw = market.original_metadata.get("market", {})
            observed = timestamp(market.data_timestamp)
            bound = (
                raw.get("ticker") == market.venue_market_id
                and raw.get("event_ticker") == market.event
                and observed is not None
                and 0 <= (now - observed).total_seconds() < 60
            )
            unsupported = [
                key
                for key in raw
                if key.startswith("fee_")
                and key != "fee_waiver_expiration_time"
                and raw[key] is not None
            ]
            waiver_raw = raw.get("fee_waiver_expiration_time")
            waiver_end = timestamp(waiver_raw)
            if not bound:
                reason = "Market fee metadata mismatched or stale"
            elif unsupported or (waiver_raw and waiver_end is None):
                reason = (
                    "Unrecognized market-specific fee override; cannot verify costs"
                )
            elif (
                kind in {"quadratic", "quadratic_with_maker_fees"}
                and multiplier is not None
                and multiplier >= 0
            ):
                rate = float(Decimal("0.07") * Decimal(str(multiplier)))
                assert observed is not None
                valid_until = min(expires, observed + timedelta(seconds=60))
                if waiver_end and now < waiver_end:
                    rate = 0.0
                    valid_until = min(valid_until, waiver_end)
                    proof["zero_fee_evidence"] = "Explicit unexpired market fee waiver"
                elif rate == 0:
                    proof["zero_fee_evidence"] = (
                        "Explicit zero multiplier in bound event/series metadata"
                    )
                mechanics = replace(
                    mechanics,
                    fee_rate=rate,
                    fee_rounding="KALSHI_BALANCE",
                    fee_status="VERIFIED_UPPER_BOUND",
                    fee_valid_until=valid_until.isoformat(),
                    # The current verified KXMLBGAME schedule is estimated
                    # directly; no unverified per-contract uncertainty buffer.
                    fee_buffer_per_contract=0,
                    fee_balance_precision=0.01,
                )
                proof["rounding_source"] = KALSHI_ROUNDING
                proof["schedule_effective_at"] = "2026-07-07"
                proof["effective_multiplier"] = multiplier
                proof["verified_series"] = series.get("ticker")
                proof["account_precision"] = (
                    "Unknown account: conservative $0.01 alignment (direct members use $0.0001)"
                )
                proof["estimate_kind"] = (
                    "Worst-case bound, not expected fees: unknown account precision and fill allocation; no rounding rebates assumed"
                )
                reason = "Series/event taker schedule and market waiver checked; six-decimal model rounding plus worst-case fragmented-fill balance rounding"
        else:
            reason = "Market-bound event and series fee metadata unavailable"
    proof["reason"] = reason
    proof["status"] = mechanics.fee_status
    return replace(
        market,
        mechanics=mechanics,
        original_metadata={**market.original_metadata, "fee_provenance": proof},
    )


def football_fee_scope(market):
    """Export only the reference-execution claim supported by fee provenance."""
    proof = getattr(market, "original_metadata", {}).get("fee_provenance", {})
    if (getattr(getattr(market, "mechanics", None), "fee_status", None) != "EXCHANGE_ONLY_ACCOUNT_UNKNOWN"
            or proof.get("status") != market.mechanics.fee_status
            or proof.get("account_costs") != "UNKNOWN: intermediary and account charges are not bounded"):
        return {}
    return {"fee_scope": "STANDARD_DIRECT_EXCHANGE_TAKER",
            "account_specific_costs": "UNKNOWN", "intermediary_costs": "UNKNOWN"}
