"""Factual, bounded football scan status; separate from BUY alert delivery."""

from collections import Counter
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import tempfile

from parallax.alerts import AlertConfig, WebhookTransport, ntfy_publish_url

MIN_INTERVAL = timedelta(hours=6)
LABEL = "RESEARCH ONLY — NOT AN ACTIONABLE BUY"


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
            if updated.tzinfo and expires.tzinfo and updated <= now < expires and matchup not in watch_games:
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
        last = datetime.fromisoformat(prior.get(league, ""))
        if now - last < MIN_INTERVAL:
            return "DEDUPLICATED", None
    except (OSError, ValueError, TypeError, AttributeError):
        prior = {}
    if not isinstance(prior, dict):
        prior = {}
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
