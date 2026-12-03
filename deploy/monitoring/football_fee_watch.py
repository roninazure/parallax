"""Inspect fee review windows in the releases selected by the production jobs."""
import ast
import plistlib
from datetime import datetime, timedelta
from pathlib import Path

JOBS = (
    ("nfl", "com.swarmedge.parallax-sports", "--root", "parallax/fees.py",
     ("PMUS_FOOTBALL_REVIEW_EXPIRES", "KALSHI_NFL_REVIEW_EXPIRES")),
    ("cfb", "com.swarmedge.parallax-cfb-restore", "--release", "scripts/cfb_live_scan.py",
     ("CFB_PMUS_FEE_EXPIRES", "CFB_KALSHI_FEE_EXPIRES")),
)


def read_expiry(value):
    if isinstance(value, ast.Call) and ast.unparse(value.func) == "datetime.fromisoformat":
        value, = value.args
    stamp = datetime.fromisoformat(ast.literal_eval(value))
    if stamp.utcoffset() is None:
        raise ValueError("Missing timezone")
    return stamp


def fee_issues(now, plist_dir=Path("/Library/LaunchDaemons")):
    issues = []
    for lane, job, flag, file, names in JOBS:
        try:
            plist = plistlib.loads((plist_dir / (job + ".plist")).read_bytes())
            args = plist["ProgramArguments"]
            release = Path(args[args.index(flag) + 1])
            assignments = {
                target.id: stmt.value for stmt in ast.parse((release / file).read_text()).body
                if isinstance(stmt, ast.Assign) for target in stmt.targets if isinstance(target, ast.Name)
            }
        except (OSError, ValueError, KeyError, IndexError, SyntaxError, plistlib.InvalidFileException):
            issues.append(f"{lane.upper()} FEE POLICY UNREADABLE")
            continue
        for venue, name in zip(("PMUS", "KALSHI"), names):
            label = f"{lane.upper()} {venue} FEE REVIEW"
            try:
                expiry = read_expiry(assignments[name])
            except (ValueError, TypeError, KeyError, SyntaxError):
                issues.append(label + " UNREADABLE")
                continue
            if now >= expiry:
                issues.append(f"{label} EXPIRED: {expiry.isoformat()}")
            elif now >= expiry - timedelta(hours=48):
                issues.append(f"{label} DUE: {expiry.isoformat()}")
    return issues
