import plistlib
from datetime import datetime, timedelta, timezone

from football_fee_watch import JOBS, fee_issues


def test_due_expired_and_unreadable(tmp_path):
    expiry = datetime(2027, 1, 2, tzinfo=timezone.utc)
    for lane, job, flag, file, names in JOBS:
        (tmp_path / (job + ".plist")).write_bytes(plistlib.dumps(
            {"ProgramArguments": ["python", flag, str(tmp_path)]}))
        source = tmp_path / file
        source.parent.mkdir(exist_ok=True)
        value = repr(expiry.isoformat())
        if lane == "cfb":
            value = f"datetime.fromisoformat({value})"
        source.write_text("".join(f"{name} = {value}\n" for name in names))
    assert fee_issues(expiry - timedelta(hours=49), tmp_path) == []
    assert sum("DUE:" in x for x in fee_issues(expiry - timedelta(hours=48), tmp_path)) == 4
    assert sum("EXPIRED:" in x for x in fee_issues(expiry, tmp_path)) == 4
    source.write_text("")
    assert sum("UNREADABLE" in x for x in fee_issues(expiry, tmp_path)) == 2
