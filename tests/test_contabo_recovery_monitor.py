import importlib.util
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest


SPEC = importlib.util.spec_from_file_location(
    "monitor", Path(__file__).parents[1] / "scripts/contabo-recovery-monitor.py"
)
monitor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(monitor)


def test_wal_coverage_across_log_rollover():
    start = "0000000100000001000000FF"
    following = "000000010000000200000000"
    assert monitor.check_wal_names(start, {start, following}) is None
    assert "missing segment" in monitor.check_wal_names(start, {start, "000000010000000200000001"})
    assert "timeline changed" in monitor.check_wal_names(start, {start, "000000020000000200000000"})


def test_public_probe_debounces_reports_and_recovers(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(monitor, "STATE", tmp_path)
    monkeypatch.setattr(monitor, "notify", lambda subject, body: calls.append((subject, body)))
    failures = {"site": "HTTP 503"}
    monitor.process("public", failures, True, 0)
    monitor.process("public", failures, False, 1)
    assert not calls
    monitor.process("public", failures, False, 2)
    assert len(calls) == 1 and "FAIL" in calls[0][0] and "HTTP 503" in calls[0][1]
    monitor.process("public", failures, False, 3)
    assert len(calls) == 1
    monitor.process("public", {}, False, 4)
    assert len(calls) == 2 and "RECOVERED" in calls[1][0]


def test_notification_failure_is_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(monitor, "STATE", tmp_path)

    def unavailable(*args):
        raise OSError("fixture")

    monkeypatch.setattr(monitor, "notify", unavailable)
    issues = {"WAL pg-relay": "fixture"}
    with pytest.raises(OSError):
        monitor.process("recovery", issues, False, 1)
    assert not monitor.read_state("recovery").get("notified")
    notifications = []
    monkeypatch.setattr(monitor, "notify", lambda *args: notifications.append(args))
    monitor.process("recovery", issues, False, 2)
    assert len(notifications) == 1


def test_watchdog_detects_missing_and_expired_heartbeats(tmp_path, monkeypatch):
    monkeypatch.setattr(monitor, "STATE", tmp_path)
    marker = tmp_path / "public.heartbeat"
    marker.touch()
    mark = marker.stat().st_mtime
    assert "public" not in monitor.watch(mark)
    assert "public" in monitor.watch(mark + monitor.STALE["public"] + 1)
    assert "recovery" in monitor.watch(mark)


def test_weekly_schedule_allows_two_hours_for_completion():
    berlin = ZoneInfo("Europe/Berlin")
    latest = datetime(2026, 11, 29, 4, 30, tzinfo=berlin)
    before = datetime(2026, 11, 29, 6, 29, tzinfo=berlin)
    after = before.replace(minute=30)
    assert monitor.expected_weekly_attempt(before.timestamp()) == latest.replace(day=22).timestamp()
    assert monitor.expected_weekly_attempt(after.timestamp()) == latest.timestamp()


def test_dump_check_handles_upload_race_and_catches_stalled_or_stale():
    now = 1_796_693_401.4
    yesterday = [now - 24 * 3600, 94_177_407, 94_177_407]
    stale_confirmed = [now - 37 * 3600, 94_177_407, 94_177_407]
    # Confirmed fresh latest passes directly.
    assert monitor.check_dump([now - 60, 94_597_609, 94_597_609], None, now) is None
    # Active upload (created seconds before or after check start) passes with fresh confirmed fallback.
    assert monitor.check_dump([now + 17, 94_597_609, 0], yesterday, now) is None
    assert monitor.check_dump([now - 300, 50_000_000, 0], yesterday, now) is None
    # Stalled or failed upload past the 10m grace fails even if yesterday is still under 36h.
    stalled = monitor.check_dump([now - monitor.DUMP_UPLOAD_GRACE - 1, 94_597_609, 0], yesterday, now)
    assert stalled and "10m upload grace" in stalled
    # Unconfirmed upload without a fresh (<36h) confirmed fallback fails.
    assert monitor.check_dump([now - 10, 94_597_609, 0], None, now) is not None
    assert monitor.check_dump([now - 10, 94_597_609, 0], stale_confirmed, now) is not None
    # Confirmed dump older than 36h or zero-size/missing dump fails.
    assert monitor.check_dump(stale_confirmed, stale_confirmed, now) is not None
    assert monitor.check_dump([now - 700, 0, 0], yesterday, now) is not None
    assert monitor.check_dump(None, yesterday, now) is not None


def test_check_recovery_ignores_retired_cmp_and_accepts_in_progress_upload_with_confirmed_fallback(tmp_path, monkeypatch):
    import json

    assert monitor.DATABASES == ("AISHL", "Website", "Relay")
    assert "CMP" not in monitor.DATABASES

    now = datetime(2026, 12, 20, 11, 0, 1, tzinfo=ZoneInfo("UTC")).timestamp()
    drill = tmp_path / ".local/state/dr-fast-pg-raise"
    drill.mkdir(parents=True)
    sunday = datetime(2026, 12, 20, 5, 35, tzinfo=ZoneInfo("Europe/Berlin")).timestamp()
    (drill / "last.env").write_text(f"LAST_RESULT=pass\nLAST_RUN={int(sunday)}\n")
    (drill / "last_success.env").write_text(f"LAST_SUCCESS={int(sunday)}\n")
    weekly = tmp_path / "weekly"
    weekly.write_text("#!/usr/bin/env python3\n")
    monkeypatch.setattr(monitor, "HOME", tmp_path)
    monkeypatch.setattr(monitor, "WEEKLY", weekly)
    payload = {
        "dumps": {
            "CMP": [now - 150 * 3600, 96_201_238, 96_201_238],
            "AISHL": [now + 17, 14_672_140, 0],
            "Website": [now - 24 * 3600, 401_493_993, 401_493_993],
            "Relay": [now - 24 * 3600, 1_211_120_417, 1_211_120_417],
        },
        "confirmed_dumps": {
            "CMP": [now - 150 * 3600, 96_201_238, 96_201_238],
            "AISHL": [now - 24 * 3600, 14_500_000, 14_500_000],
            "Website": [now - 24 * 3600, 401_493_993, 401_493_993],
            "Relay": [now - 24 * 3600, 1_211_120_417, 1_211_120_417],
        },
        "wal": {
            "pg-shared": [now - 60, 4000],
            "pg-relay": [now - 60, 4000],
        },
    }
    monkeypatch.setattr(monitor, "ssh", lambda *args, **kwargs: json.dumps(payload).encode())
    assert monitor.check_recovery(now) == {}
    # Once the unconfirmed AISHL upload ages past the 10m grace, recovery must alert,
    # while retired CMP remains absent from failures.
    failures = monitor.check_recovery(now + monitor.DUMP_UPLOAD_GRACE + 60)
    assert "dump AISHL" in failures
    assert "dump CMP" not in failures


def test_public_targets_use_canonical_production_url():
    assert "https://datatalks.club/" in monitor.PUBLIC
    assert "https://prod.datatalks.club/" not in monitor.PUBLIC


def test_check_public_distinguishes_dns_misconfiguration_from_outage(monkeypatch):
    import subprocess

    monkeypatch.setattr(
        monitor,
        "PUBLIC",
        (
            "https://ok.example/",
            "https://missing.example/",
            "https://timeout.example/",
            "https://error.example/",
        ),
    )

    def fake_command(args, data=None, timeout=45):
        url = args[-1]
        if url == "https://ok.example/":
            return b"200"
        if url == "https://missing.example/":
            raise subprocess.CalledProcessError(6, args)
        if url == "https://timeout.example/":
            raise subprocess.CalledProcessError(28, args)
        return b"503"

    monkeypatch.setattr(monitor, "command", fake_command)
    failures = monitor.check_public()
    assert "https://ok.example/" not in failures
    assert failures["https://missing.example/"] == "Monitor misconfiguration: hostname does not resolve"
    assert failures["https://timeout.example/"] == "HTTPS or response timeout"
    assert failures["https://error.example/"] == "HTTP 503"


def test_direct_smtp_fallback_sends_multipart_alternative_html(monkeypatch):
    import subprocess
    from email import policy
    from email.parser import BytesParser

    sent = []

    def fake_command(args, data=None, timeout=45):
        if "relay_send_alert" in " ".join(args):
            raise subprocess.CalledProcessError(1, args)
        sent.append((args, data))
        return b""

    monkeypatch.setattr(monitor, "command", fake_command)
    transport = monitor.notify(
        "[contabo-monitor] FAIL public",
        "https://datatalks.club/: HTTP <503>\nSecond line\n\nNext paragraph.",
    )
    assert transport == "direct SMTP"
    assert len(sent) == 1
    parsed = BytesParser(policy=policy.default).parsebytes(sent[0][1])
    assert parsed.get_content_type() == "multipart/alternative"
    html_body = parsed.get_body(preferencelist=("html",)).get_content()
    assert '<p><a href="https://datatalks.club/">https://datatalks.club/</a>: HTTP &lt;503&gt;<br>Second line</p>' in html_body
    assert "<p>Next paragraph.</p>" in html_body
