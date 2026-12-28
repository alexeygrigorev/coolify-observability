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
        "website": {
            "dump": {"state": "confirmed", "timestamp": now.timestamp() - 26 * 3600 - 1, "bytes": 428487549},
            "base": {"state": "missing"},
            "wal": {"state": "confirmed", "timestamp": now.timestamp() - 120},
        },
        "wal": {"pg-shared": [now.timestamp() - 1800, 400], "pg-relay": [now.timestamp() - 60, 10]},
    }, {}, {}, [])
    assert "CMP ·" not in result
    assert "Website · dump 26h 00m STALE, 428.5 MB, S3 confirmed · base missing in S3 · WAL fresh, 2m" in result
    assert "AISHL · dump 10m, 1.0 MB, S3 missing" in result
    assert "Relay · dump 10m, 1.0 MB, S3 confirmed · WAL fresh" in result


def test_website_s3_unknown_is_distinct_from_missing():
    now = datetime(2026, 12, 28, 12, tzinfo=weekly.BERLIN)
    result = weekly.website_backup_line(now, {
        "dump": {"state": "unknown", "reason": "AccessDenied"},
        "base": {"state": "missing"},
    })
    assert result == "Website · dump unavailable, S3 unknown · base missing in S3 · WAL unknown"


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


def test_postgres_reports_previous_confirmed_dump_during_upload_race(tmp_path, monkeypatch):
    import os

    retired_cmp = tmp_path / "cmp-pg-shared-20261214T0230+0100.dump.gz"
    retired_cmp.write_bytes(b"c" * 90)
    (tmp_path / "website-pg-shared-20261208T0230+0100.dump.gz").write_bytes(b"retired")
    old_dump = tmp_path / "aisl-pg-shared-20261207T0230+0100.dump.gz"
    new_dump = tmp_path / "aisl-pg-shared-20261208T0230+0100.dump.gz"
    old_dump.write_bytes(b"a" * 100)
    new_dump.write_bytes(b"b" * 120)
    os.utime(old_dump, (1_700_000_000, 1_700_000_000))
    os.utime(new_dump, (1_700_086_400, 1_700_086_400))

    monkeypatch.setattr(weekly, "run", lambda args: f"bucket\ncoolify/postgres\n{tmp_path}\n")
    monkeypatch.setattr(weekly, "log_lines", lambda path: iter(()))

    seen_keys = []
    sizes = {
        "coolify/postgres/pg-shared/aisl/2026/12/08/aisl-pg-shared-20261208T0230+0100.dump.gz": 0,
        "coolify/postgres/pg-shared/aisl/2026/12/07/aisl-pg-shared-20261207T0230+0100.dump.gz": 100,
    }

    def fake_s3_size(bucket, key):
        seen_keys.append(key)
        return sizes[key]

    monkeypatch.setattr(weekly, "s3_size", fake_s3_size)
    result = weekly.postgres()
    assert "CMP" not in result["dumps"]
    assert "Website" not in result["dumps"]
    assert result["dumps"]["AISHL"] == [1_700_086_400.0, 120, 0]
    assert result["confirmed_dumps"]["AISHL"] == [1_700_000_000.0, 100, 100]
    assert len(seen_keys) == 2

    # When the newest dump is confirmed in S3, older dumps are not queried.
    seen_keys.clear()
    sizes["coolify/postgres/pg-shared/aisl/2026/12/08/aisl-pg-shared-20261208T0230+0100.dump.gz"] = 120
    result = weekly.postgres()
    assert result["dumps"]["AISHL"] == [1_700_086_400.0, 120, 120]
    assert result["confirmed_dumps"]["AISHL"] == [1_700_086_400.0, 120, 120]
    assert len(seen_keys) == 1

    # On S3 API errors (None), stop early without falling back.
    seen_keys.clear()
    sizes["coolify/postgres/pg-shared/aisl/2026/12/08/aisl-pg-shared-20261208T0230+0100.dump.gz"] = None
    result = weekly.postgres()
    assert result["dumps"]["AISHL"] == [1_700_086_400.0, 120, None]
    assert "AISHL" not in result["confirmed_dumps"]
    assert len(seen_keys) == 1
