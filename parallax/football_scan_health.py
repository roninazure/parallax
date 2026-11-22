"""Factual, bounded football scan status; separate from BUY alert delivery."""

from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import json
import os
from pathlib import Path
import tempfile

from parallax.alerts import AlertConfig, WebhookTransport, ntfy_publish_url

MIN_INTERVAL = timedelta(hours=6)
LABEL = "RESEARCH ONLY — NOT AN ACTIONABLE BUY"
PMUS_RESEARCH_THETA = Decimal("0.095")
PMUS_FEE_SOURCE = "https://docs.polymarket.us/fees"
KALSHI_FEE_SOURCE = "https://kalshi.com/docs/kalshi-fee-schedule.pdf"
KALSHI_ROUNDING_SOURCE = "https://docs.kalshi.com/getting_started/fee_rounding"
# A research-only review window; it never changes the expired BUY fee policy.
RESEARCH_REVIEW_START = datetime(2026, 11, 21, 5, 1, tzinfo=UTC)
RESEARCH_REVIEW_EXPIRES = datetime(2026, 11, 28, 5, 0, tzinfo=UTC)


def _utc_timestamp(value: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else None


def _research_candidates(league: str, scan: dict, completed_at: datetime) -> list[str]:
    """Find fresh PMUS WATCH rows passing an exchange-only fee screen.

    This screen cannot certify all-in costs or produce an actionable BUY.
    Kalshi rows are excluded until venue-origin market override metadata exists.
    """
    if not RESEARCH_REVIEW_START <= completed_at < RESEARCH_REVIEW_EXPIRES:
        return []
    rows = scan.get("summary", {}).get("rows", []) if league == "NFL" else scan.get("rows", [])
    candidates: list[str] = []
    seen_games: set[str] = set()
    for row in rows:
        gates = row.get("failed_gates")
        if (
            row.get("venue") != "PMUS"
            or row.get("verdict") != "WATCH"
            or row.get("publication_eligible") is not False
            or row.get("status") != "CURRENT"
            or row.get("data_freshness") != "FRESH"
            or row.get("acquisition_status") != "ACQUIRED"
            or (league == "CFB" and row.get("market_status") != "OPEN")
            or row.get("mapping_status") not in {"MAPPED", "MAPPED_GAME_WINNER"}
            or not isinstance(gates, list)
            or any(not isinstance(gate, str) for gate in gates)
            or "fees_unknown" not in gates
            or not set(gates) <= {"fees_unknown", "risk_reward"}
        ):
            continue
        game_id = row.get("game_id")
        updated = _utc_timestamp(row.get("updated_at"))
        expires = _utc_timestamp(row.get("expires_at"))
        starts = _utc_timestamp(row.get("game_start"))
        if (
            not isinstance(game_id, str) or not game_id or game_id in seen_games
            or updated is None or expires is None or starts is None
            or not updated <= completed_at < expires
            or completed_at - updated > timedelta(seconds=60)
            or starts <= completed_at
        ):
            continue
        try:
            price = Decimal(str(row["executable_price"]))
            raw_edge = Decimal(str(row["raw_edge"])) / 100
            liquidity = Decimal(str(row["liquidity"]))
            if not (price.is_finite() and raw_edge.is_finite() and liquidity.is_finite()):
                continue
            if not (0 < price < 1 and liquidity > 0):
                continue
            # Round upward to a full cent per contract, above the documented
            # half-even order fee. Rebates never lower this research screen.
            fee = (PMUS_RESEARCH_THETA * price * (1 - price) * 100).to_integral_value(rounding=ROUND_CEILING) / 100
            if raw_edge <= fee:
                continue
        except (KeyError, TypeError, InvalidOperation):
            continue
        label = row.get("matchup") if league == "CFB" else game_id.replace("_", " ")
        selected = row.get("selected_team")
        if not isinstance(label, str) or not label or len(label) > 100:
            continue
        if isinstance(selected, str) and selected and len(selected) <= 50:
            label += f" ({selected})"
        candidates.append(label)
        seen_games.add(game_id)
        if len(candidates) == 2:
            break
    return candidates


def _summary(league: str, scan: dict, completed_at: str) -> str:
    if not isinstance(scan, dict) or scan.get("read_only") is not True:
        raise ValueError(f"{league} completed scan output is required")
    if not isinstance(completed_at, str) or not completed_at:
        raise ValueError(f"{league} completion time is required")
    try:
        parsed_time = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{league} completion time is invalid") from exc
    if parsed_time.tzinfo is None:
        raise ValueError(f"{league} completion time needs a timezone")

    rows = scan.get("summary", {}).get("rows") if league == "NFL" else scan.get("rows")
    expected = scan.get("prospective_captured")
    if not isinstance(rows, list) or type(expected) is not int or expected < 0:
        raise ValueError(f"{league} evaluated-side counts are unavailable")
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"{league} evaluated-side rows are invalid")
    # NFL also includes discovered-but-unscored rows in its summary.
    scored_rows = [row for row in rows if row.get("verdict") is not None]
    if len(scored_rows) != expected:
        raise ValueError(f"{league} evaluated-side rows are incomplete")
    if any(
        not isinstance(row.get("game_id"), str)
        or not row["game_id"]
        or row.get("verdict") not in {"BUY", "WATCH", "PASS"}
        for row in scored_rows
    ):
        raise ValueError(f"{league} evaluated-side rows are invalid")

    verdicts = Counter(row["verdict"] for row in scored_rows)
    games = len({row["game_id"] for row in scored_rows})
    return (
        f"{league}: completed {parsed_time.isoformat()}; "
        f"evaluated games {games}; evaluated sides {expected}; "
        f"BUY {verdicts['BUY']}, WATCH {verdicts['WATCH']}, PASS {verdicts['PASS']}"
    )


def draft_league_notification(league: str, scan: dict, *, completed_at: str, state: str) -> dict[str, str]:
    """Summarize only the just-completed scanner output."""
    if league not in {"NFL", "CFB"} or state not in {"RUNNING", "DEGRADED"}:
        raise ValueError("invalid football lane state")
    summary = _summary(league, scan, completed_at)
    now = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
    research_candidates = _research_candidates(league, scan, now.astimezone(UTC))
    watch_games: list[str] = []
    if league == "CFB":
        for row in scan["rows"]:
            if row.get("verdict") != "WATCH" or row.get("status") != "CURRENT" or row.get("data_freshness") != "FRESH":
                continue
            matchup = row.get("matchup")
            if not isinstance(matchup, str) or not matchup or len(matchup) > 100:
                continue
            try:
                updated = datetime.fromisoformat(row["updated_at"].replace("Z", "+00:00"))
                expires = datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00"))
            except (KeyError, AttributeError, ValueError, TypeError):
                continue
            starts = _utc_timestamp(row.get("game_start"))
            if (
                updated.tzinfo and expires.tzinfo and updated <= now < expires
                and now - updated <= timedelta(seconds=60)
                and starts is not None and starts > now.astimezone(UTC)
                and matchup not in watch_games
            ):
                watch_games.append(matchup)
            if len(watch_games) == 2:
                break
    return {
        "title": f"PARALLAX {league} research scan",
        "message": (
            f"{LABEL}\nScanner {state}. {summary}\n"
            "BUY eligibility fee-blocked: account-specific all-in taker fees remain unverified. "
            "BUY/WATCH/PASS are scanner verdict counts, not trade instructions."
            + ("\nCurrent WATCH matchups (research): " + "; ".join(watch_games) if watch_games else "")
            + (
                "\nRESEARCH CANDIDATE — exchange-fee screen only at scan time: "
                + "; ".join(research_candidates)
                + ". PMUS straight taker theta 0.095 (Nov 14, 2026 app tier ceiling); "
                "API theta 0.0695 effective Nov 21, 2026; 70% rebate through Dec 31 excluded. "
                f"Source: {PMUS_FEE_SOURCE}. Intermediary, broker, FCM and other account costs UNKNOWN; "
                "no executable or all-in net-profit claim. Recheck live quotes. "
                "Kalshi NFL/CFB game series list base 0.07 × multiplier 1 (Jul 7, 2026); "
                "market overrides and account costs are unverified, so Kalshi is excluded. "
                f"Sources: {KALSHI_FEE_SOURCE}; {KALSHI_ROUNDING_SOURCE}. "
                "Research fee review expires Nov 28, 2026 at 00:00 ET."
                if research_candidates else ""
            )
        ),
        "priority": "NORMAL",
    }


def publish_league_notification(
    league: str, scan: dict, *, completed_at: str, state: str, state_dir: Path,
    config: AlertConfig | None = None, transport: WebhookTransport | None = None,
) -> tuple[str, int | None]:
    """Send at most one routine status per league per six hours, including failed attempts."""
    draft = draft_league_notification(league, scan, completed_at=completed_at, state=state)
    config = config or AlertConfig.load()
    if config.mode != "ntfy" or not config.ntfy_topic:
        return "DISABLED", None
    path = state_dir / "football_info_notifications.json"
    now = datetime.fromisoformat(completed_at.replace("Z", "+00:00")).astimezone(UTC)
    try:
        prior = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        prior = {}
    if not isinstance(prior, dict):
        prior = {}
    last_value = prior.get(league)
    if isinstance(last_value, str):
        try:
            last = datetime.fromisoformat(last_value.replace("Z", "+00:00"))
            if now - last < MIN_INTERVAL:
                return "DEDUPLICATED", None
        except (ValueError, TypeError):
            pass
    prior[league] = now.isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".football-info.", delete=False) as handle:
        json.dump(prior, handle)
        temporary = Path(handle.name)
    os.replace(temporary, path)
    result = (transport or WebhookTransport()).post_json(
        ntfy_publish_url(config.ntfy_server),
        {"topic": config.ntfy_topic, "title": draft["title"], "message": draft["message"], "priority": 3},
    )
    return result.status, result.http_status


def draft_football_scan_health_notification(
    nfl_scan: dict,
    cfb_scan: dict,
    *,
    nfl_completed_at: str,
    cfb_completed_at: str,
) -> dict[str, str]:
    """Return an inert notification draft from complete saved scanner outputs."""
    nfl = _summary("NFL", nfl_scan, nfl_completed_at)
    cfb = _summary("CFB", cfb_scan, cfb_completed_at)
    return {
        "title": "PARALLAX football scan health — informational",
        "message": (
            f"{LABEL}. Scan execution summary only. BUY counts are scoring verdicts, "
            "not actionable alerts or trade instructions.\n"
            f"{nfl}\n{cfb}"
        ),
        "priority": "NORMAL",
    }
