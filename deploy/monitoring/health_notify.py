#!/usr/bin/env python3
import argparse
import json
import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path
from datetime import datetime, timezone

from football_fee_watch import fee_issues

os.umask(0o077)

base = Path.home() / "Library/Application Support/SwarmEdge"
monitor = base / "monitoring"
state_file = monitor / "notify_state.json"

parser = argparse.ArgumentParser()
parser.add_argument("--send", action="store_true")
parser.add_argument("--simulate-failure", action="store_true")
args = parser.parse_args()

if args.send and args.simulate_failure:
    sys.exit("STOP: Simulated failures cannot send notifications")

try:
    result = subprocess.run(
        ["/usr/bin/python3", str(monitor / "health_watch.py")],
        capture_output=True, text=True, timeout=20
    )
    issues = [
        line.removeprefix("ALERT: ").strip()
        for line in result.stdout.splitlines()
        if line.startswith("ALERT: ")
    ]
    if result.returncode or "=== HEALTH VERDICT ===" not in result.stdout:
        issues.append("HEALTH CHECK EXECUTION FAILED")
except (OSError, subprocess.TimeoutExpired):
    issues = ["HEALTH CHECK EXECUTION FAILED"]

issues.extend(fee_issues(datetime.now(timezone.utc)))

if args.simulate_failure:
    issues = ["SIMULATED SCHEDULER FAILURE"]

try:
    previous = json.loads(state_file.read_text()) if state_file.exists() else {}
except (OSError, ValueError):
    sys.exit("STOP: Notification state unreadable; refusing possible alert flood")

signature = "|".join(sorted(set(x.split(":", 1)[0] for x in issues)))
now = time.time()
was_active = bool(previous.get("active"))

if issues:
    notify = (
        not was_active
        or signature != previous.get("signature")
        or now - previous.get("last_sent", 0) >= 21600
    )
    title = "PARALLAX HEALTH ALERT"
    message = "\n".join(issues)
else:
    notify = was_active
    title = "PARALLAX HEALTH RECOVERED"
    message = "Previously reported health problems have cleared."

print("HEALTH:", "ALERT" if issues else "PASS")
for issue in issues:
    print("ISSUE:", issue)
print("NOTIFICATION:", "REQUIRED" if notify else "SUPPRESSED")

if not args.send:
    print("DRY RUN: No notification sent; no state modified")
    sys.exit(0)

if not notify:
    sys.exit(0)

active = plistlib.loads(
    Path("/Library/LaunchDaemons/com.swarmedge.parallax-sports.plist").read_bytes()
)
launch_args = active["ProgramArguments"]
root = launch_args[launch_args.index("--root") + 1]
if sys.version_info < (3, 11):
    os.execv(launch_args[0], [launch_args[0], __file__, *sys.argv[1:]])
sys.path.insert(0, root)

from parallax.alerts import AlertConfig, WebhookTransport, ntfy_publish_url

config = AlertConfig.load()
if config.mode != "ntfy" or not config.ntfy_topic:
    sys.exit("STOP: ntfy configuration unavailable")

response = WebhookTransport().post_json(
    ntfy_publish_url(config.ntfy_server),
    {
        "topic": config.ntfy_topic,
        "title": title,
        "message": message,
        "priority": 4 if issues else 3,
        "tags": ["warning"] if issues else ["white_check_mark"],
    },
)

if response.status != "SENT":
    sys.exit(f"NOTIFICATION FAILED: {response.error_code}")

new_state = {
    "active": bool(issues),
    "signature": signature,
    "last_sent": now,
}
tmp = state_file.with_suffix(".tmp")
tmp.write_text(json.dumps(new_state))
tmp.replace(state_file)
print("NOTIFICATION SENT")
