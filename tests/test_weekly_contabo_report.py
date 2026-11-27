from collections import Counter
from datetime import datetime
import importlib.util
from pathlib import Path
import subprocess


spec = importlib.util.spec_from_file_location(
    "weekly", Path(__file__).resolve().parents[1] / "scripts/weekly_contabo_report.py"
)
weekly = importlib.util.module_from_spec(spec)
spec.loader.exec_module(weekly)


def test_alert_episodes_join_chunks_and_distinguish_current_instances():
    labels = {"alertname": "Disk", "host": "a"}
    rows = [
        {"metric": {**labels, "__name__": "ALERTS", "alertstate": "firing"},
         "timestamps": [95000, 125000], "values": [1, 1]},
        {"metric": labels, "timestamps": [155000, 260000], "values": [1, 1]},
        {"metric": {**labels, "host": "b"}, "timestamps": [50000], "values": [1]},
    ]
    active = {tuple(sorted(labels.items()))}
    assert weekly.vm_episodes(rows, active, 100)["Disk"] == Counter(raised=2, firing=1, resolved=1)


def test_dump_and_wal_distinguish_missing_unknown_and_stale():
    now = datetime(2026, 11, 27, 22, tzinfo=weekly.BERLIN)
    result = weekly.report(now, {
        "dumps": {"CMP": [now.timestamp() - 140000, 2000, None],
                  "AISHL": [now.timestamp() - 600, 1000000, 0],
                  "Relay": [now.timestamp() - 600, 1000000, 1000000]},
        "wal": {"pg-shared": [now.timestamp() - 1800, 400], "pg-relay": [now.timestamp() - 60, 10]},
    }, {}, {}, [])
    assert "CMP · dump 38h 53m STALE, 0.0 MB, S3 unknown · WAL STALE" in result
    assert "AISHL · dump 10m, 1.0 MB, S3 missing" in result
    assert "Relay · dump 10m, 1.0 MB, S3 confirmed · WAL fresh" in result


def test_deadman_dry_run_and_confirmation(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    directory = tmp_path / weekly.SUCCESS_DIR
    directory.mkdir(parents=True)
    calls = []
    monkeypatch.setattr(weekly, "run", lambda args: calls.append(args))
    monday = datetime(2026, 11, 30, 13, tzinfo=weekly.BERLIN)
    weekly.deadman(monday.replace(hour=12), "2026-W49", False)
    assert not calls
    weekly.deadman(monday, "2026-W49", True)
    assert "Would report" in capsys.readouterr().out
    assert not calls
    (directory / "last-success").write_text("2026-W49\n")
    weekly.deadman(monday, "2026-W49", False)
    assert not calls


def test_failed_alert_does_not_mark_it_notified(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    directory = tmp_path / weekly.SUCCESS_DIR
    directory.mkdir(parents=True)

    def send(args):
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(weekly, "run", send)
    monday = datetime(2026, 11, 30, 13, tzinfo=weekly.BERLIN)
    try:
        weekly.deadman(monday, "2026-W49", False)
    except subprocess.CalledProcessError:
        assert not (directory / "last-alert").exists()
    else:
        raise AssertionError("expected the transport error to surface")
