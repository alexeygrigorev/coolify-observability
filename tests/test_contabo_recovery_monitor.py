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
