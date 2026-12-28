#!/usr/bin/env python3
"""Collect production backup and alert status without sending unless requested."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import gzip
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


BERLIN = ZoneInfo("Europe/Berlin")
UTC = timezone.utc
DATABASES = (
    ("AISHL", "aisl", "pg-shared"),
    ("Website", "website", "pg-website"),
    ("Relay", "relay", "pg-relay"),
)
DUMP_LIMIT = 36 * 3600
WAL_LIMIT = 20 * 60
HOOK = "https://dapier.dtcdev.click/hooks/webhook/weekly-contabo-digest"
SUCCESS_DIR = Path(".local/state/weekly-contabo-report")
HOST_ALERT = re.compile(
    r"^(\S+) (?:ALERT|DEV-ALERT) (?:check=([\w.-]+) )?"
    r"(?:subject='\[[^]]+\] )?(FAIL|WARN|CRIT|RECOVERED|AUTOHEALED)\b"
)
HOST_LOGS = {
    "contabo-a": {"health": "/var/log/coolify-healthcheck.log"},
    "contabo-b": {
        "health": "/var/log/coolify-healthcheck.log",
        "relay-watchdog": "/var/log/relay-pg-dns-watchdog.log",
    },
    "local": {
        "deadman": ".local/state/contabo-deadman/cron.log",
        "dr": ".local/state/dr-raise-stale-check/cron.log",
        "disk": ".local/state/hetzner-disk-check/cron.log",
        "mirror": ".local/state/storagebox-sync/staleness.log",
    },
}
WAL_UPLOAD = re.compile(
    r"^(\S+) wal-shipper stack=(pg-shared|pg-relay) seg=[0-9A-F]+ archived s3=s3://([^/]+)/([^\s]+)"
)


def run(args, data=None, timeout=45):
    return subprocess.run(
        args, input=data, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        check=True, timeout=timeout,
    ).stdout


def ssh(host, *command, data=None, timeout=45):
    return run(
        ["ssh", "-oBatchMode=yes", "-oConnectTimeout=8", host, *command],
        data, timeout,
    )


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def log_lines(path, rotations=True):
    files = list(path.parent.glob(path.name + ".*")) if rotations else []
    if not path.exists():
        raise FileNotFoundError(path.name)
    for file in (path, *files):
        if file != path and not re.fullmatch(r"\.\d+(?:\.gz)?", file.name.removeprefix(path.name)):
            continue
        opener = gzip.open if file.suffix == ".gz" else open
        with opener(file, "rt", errors="replace") as stream:
            yield from stream


def s3_size(bucket, key):
    try:
        out = run([
            "bash", "-c",
            'set -a; source /etc/coolify-pg-dump.env; set +a; '
            'aws s3api head-object --bucket "$1" --key "$2" --query ContentLength --output text',
            "weekly-status", bucket, key,
        ], timeout=15)
        return int(out)
    except subprocess.CalledProcessError as exc:
        if "(404)" in exc.stderr or "Not Found" in exc.stderr:
            return 0
    except (ValueError, subprocess.TimeoutExpired):
        pass
    return None


def postgres():
    conf = run([
        "bash", "-c",
        'source /etc/coolify-pg-dump.env; printf "%s\\n" "$S3_BUCKET" "${S3_PREFIX:-coolify/postgres}" '
        '"${DUMP_DIR:-/var/backups/coolify-postgres}"',
    ]).splitlines()
    bucket, prefix, directory = conf
    result = {"dumps": {}, "confirmed_dumps": {}, "wal": {}}
    for label, db, stack in DATABASES:
        if stack == "pg-website":
            continue
        entries = []
        for file in Path(directory).glob(f"{db}-{stack}-*.dump.gz"):
            if not re.fullmatch(r".+-\d{8}T\d{4}[+-]\d{4}\.dump\.gz", file.name):
                continue
            try:
                stat = file.stat()
            except FileNotFoundError:
                continue
            entries.append((stat.st_mtime, stat.st_size, file))
        if not entries:
            continue
        entries.sort(key=lambda item: item[0], reverse=True)
        for index, (mtime, size, file) in enumerate(entries):
            stamp = file.name.removeprefix(f"{db}-{stack}-").removesuffix(".dump.gz")
            date = datetime.strptime(stamp, "%Y%m%dT%H%M%z")
            key = f"{prefix}/{stack}/{db}/{date:%Y/%m/%d}/{file.name}"
            remote_size = s3_size(bucket, key)
            record = [mtime, size, remote_size]
            if index == 0:
                result["dumps"][label] = record
            if size and remote_size == size:
                result["confirmed_dumps"][label] = record
                break
            if remote_size is None:
                break
    uploads = {}
    for line in log_lines(Path("/var/log/coolify-wal-shipper.log")):
        match = WAL_UPLOAD.match(line)
        if match:
            date, stack, wal_bucket, key = match.groups()
            if stack not in uploads or date > uploads[stack][0]:
                uploads[stack] = date, wal_bucket, key
    for stack, (date, wal_bucket, key) in uploads.items():
        result["wal"][stack] = [timestamp(date), s3_size(wal_bucket, key)]
    return result


def host_alerts(host, start):
    counts = defaultdict(Counter)
    errors = []
    for family, path in HOST_LOGS[host].items():
        try:
            for line in log_lines(Path(path).expanduser()):
                match = HOST_ALERT.match(line)
                if not match:
                    continue
                date, name, level = match.groups()
                if timestamp(date) < start:
                    continue
                # Coolify's container suffix changes with each deployment.
                name = re.sub(r"-[a-z0-9]{24,}$", "", name or "")
                rule = family + (f"/{name}" if name else "")
                counts[rule]["resolved" if level in ("RECOVERED", "AUTOHEALED") else "raised"] += 1
        except OSError:
            errors.append(f"{host} {family}")
    now = datetime.now(UTC).timestamp()
    home = Path.home() / ".local/state"
    state_dirs = ({"deadman": home / "contabo-deadman", "disk": home / "hetzner-disk-check"}
                  if host == "local" else {"health": Path("/var/lib/coolify-healthcheck")})
    for family, directory in state_dirs.items():
        for state in directory.glob("*.state"):
            if now - state.stat().st_mtime < WAL_LIMIT and state.read_text().startswith("STATUS=FAIL\n"):
                counts[f"{family}/{state.stem}"]["firing"] = 1
    if host == "local":
        for family in ("dr", "mirror"):
            path = Path(HOST_LOGS[host][family]).expanduser()
            if path.is_file() and now - path.stat().st_mtime < 26 * 3600:
                recent = [line.split(" ", 2)[1] for line in log_lines(path, rotations=False)
                          if re.match(r"^\S+ (?:OK|FAIL):", line)]
                if recent and recent[-1] == "FAIL:":
                    counts[family]["firing"] = 1
    return dict(counts), errors


def vm_episodes(rows, active, start):
    """Count runs of firing samples per label set, joining export chunks."""
    series = defaultdict(set)
    for row in rows:
        metric = row["metric"]
        labels = tuple(sorted(
            (k, v) for k, v in metric.items() if k not in ("__name__", "alertstate")
        ))
        series[labels].update(
            ts / 1000 for ts, value in zip(row["timestamps"], row["values"]) if value == 1
        )
    counts = defaultdict(Counter)
    for labels, times in series.items():
        tags = dict(labels)
        name = tags["alertname"]
        # Main evaluator runs every 30s, log evaluator every 2m. A missing
        # single evaluation is tolerated before counting a separate episode.
        max_gap = 300 if tags.get("evaluator") == "vmalert-vl" else 75
        previous = None
        overlaps = False
        for current in sorted(times):
            if previous is not None and current - previous > max_gap:
                if overlaps:
                    counts[name]["resolved"] += 1
                overlaps = False
            if current >= start and not overlaps:
                counts[name]["raised"] += 1
                overlaps = True
            previous = current
        if overlaps and labels not in active:
            counts[name]["resolved"] += 1
    for labels in active:
        counts[dict(labels)["alertname"]]["firing"] += 1
    return counts


def vm_alerts(start):
    query = urlencode({
        "match[]": 'ALERTS{alertstate="firing"}', "start": int(start - 300),
    })
    raw = ssh("contabo-a", "curl", "-fsS", f"'http://127.0.0.1:8428/api/v1/export?{query}'")
    # Read vmalert directly so inhibited or silenced alerts still count.
    current = set()
    for port in (8880, 8881):
        response = json.loads(ssh("contabo-a", "curl", "-fsS", f"http://127.0.0.1:{port}/api/v1/alerts"))
        if response["status"] != "success":
            raise ValueError("vmalert query failed")
        current.update(
            tuple(sorted((k, v) for k, v in alert["labels"].items() if k != "alertstate"))
            for alert in response["data"]["alerts"] if alert["state"] == "firing"
        )
    return vm_episodes((json.loads(line) for line in raw.splitlines()), current, start)


def age(seconds):
    if seconds < 0:
        return "unknown"
    minutes = int(seconds // 60)
    if minutes >= 60:
        return f"{minutes // 60}h {minutes % 60:02d}m"
    return f"{minutes}m"


def restore_line(path):
    try:
        fields = dict(line.split("=", 1) for line in path.read_text().splitlines())
        date = datetime.fromtimestamp(int(fields.get("LAST_RUN", fields.get("LAST_SUCCESS"))), BERLIN)
        timing = int(fields["LAST_RTO"])
        outcome = fields.get("LAST_RESULT", "pass")
        if outcome not in {"pass", "ok", "fail"}:
            raise ValueError("unknown drill result")
        description = f"FAILED after {timing}s" if outcome == "fail" else f"passed in {timing}s"
        return f"{date:%d %b %H:%M} {description}"
    except (OSError, ValueError, TypeError, KeyError):
        return "unavailable"


def website_backup_line(now, backup):
    def artifact(kind, max_age=None):
        entry = backup.get(kind, {})
        state = entry.get("state")
        if state == "missing":
            return f"{kind} missing in S3"
        if state != "confirmed":
            return f"{kind} unavailable, S3 unknown"
        elapsed = now.timestamp() - entry["timestamp"]
        stale = " STALE" if max_age is not None and elapsed > max_age else ""
        return f"{kind} {age(elapsed)}{stale}, {entry['bytes'] / 1e6:.1f} MB, S3 confirmed"

    wal = backup.get("wal", {})
    wal_text = "WAL unknown"
    if wal.get("state") == "confirmed":
        elapsed = now.timestamp() - wal["timestamp"]
        wal_text = f"WAL {'STALE' if elapsed > WAL_LIMIT else 'fresh'}, {age(elapsed)}"
    return f"Website · {artifact('dump', 26 * 3600)} · {artifact('base')} · {wal_text}"


def report(now, backups, metrics, monitors, errors):
    lines = [f"Contabo weekly status · {now:%d %b %Y}", "", "Production backups"]
    for label, _, stack in DATABASES:
        if label == "Website":
            lines.append(website_backup_line(now, backups.get("website", {})))
            continue
        dump = backups.get("dumps", {}).get(label)
        if dump:
            mtime, size, remote_size = dump
            elapsed = now.timestamp() - mtime
            remote = ("confirmed" if remote_size == size and size else
                      "unknown" if remote_size is None else "missing" if not remote_size else "size mismatch")
            freshness = " STALE" if elapsed > DUMP_LIMIT else ""
            dump_text = f"dump {age(elapsed)}{freshness}, {size / 1e6:.1f} MB, S3 {remote}"
        else:
            dump_text = "dump unavailable, S3 unknown"
        wal = backups.get("wal", {}).get(stack)
        if wal:
            elapsed = now.timestamp() - wal[0]
            state = ("unknown" if wal[1] is None else "missing in S3" if not wal[1] else
                     "STALE" if elapsed > WAL_LIMIT else "fresh")
            wal_text = f"WAL {state}, {age(elapsed)}"
        else:
            wal_text = "WAL unknown"
        lines.append(f"{label} · {dump_text} · {wal_text}")
    drill = Path.home() / ".local/state/dr-fast-pg-raise"
    lines.extend([
        f"Restore drill · {restore_line(drill / 'last.env')}",
        f"Last successful drill · {restore_line(drill / 'last_success.env')}",
        "", "Alert episodes, last 7 days (seen / firing now / resolved)",
    ])
    lines.extend(
        f"{name} {stat['raised']}/{stat['firing']}/{stat['resolved']}"
        for name, stat in sorted(metrics.items())
    )
    if not metrics:
        lines.append("None recorded." if "VictoriaMetrics alerts" not in errors else "Unavailable.")
    lines.extend(["", "Host monitors (raised / currently failing / recovered; notifications may repeat)"])
    lines.extend(
        f"{name} {stat.get('raised', 0)}/{stat.get('firing', 0)}/{stat.get('resolved', 0)}"
        for name, stat in sorted(monitors.items())
    )
    if not monitors:
        lines.append("None recorded in available logs.")
    if errors:
        lines.extend(["", "Sources unavailable · " + ", ".join(errors)])
    return "\n".join(lines)


def deliver(token_file, week, message):
    token = token_file.read_text().strip()
    if not token:
        raise ValueError("Dapier webhook credential missing")
    request = Request(
        HOOK, data=json.dumps({"week": week, "text": message}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=30) as response:
            if response.status != 200:
                raise RuntimeError(f"Dapier response HTTP {response.status}; delivery unconfirmed")
            receipt = json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"Dapier response HTTP {exc.code}; delivery unconfirmed") from None
    if not str(receipt.get("message_id", "")).isdigit():
        raise RuntimeError("Dapier response lacks Telegram confirmation")
    # Only a Telegram receipt may advance the marker read by the off-host check.
    ssh("contabo-a", "umask 077;", "cat >", str(SUCCESS_DIR / "last-success.tmp"),
        "&& mv", str(SUCCESS_DIR / "last-success.tmp"), str(SUCCESS_DIR / "last-success"),
        data=week + "\n")
    print(f"Telegram confirmed for {week}")


def week_id(now):
    return now.strftime("%G-W%V")


def deadman(now, first_week, dry_run):
    """On the other host, alert once per week after the delivery deadline."""
    week = week_id(now)
    if week < first_week:
        return
    directory = Path.home() / SUCCESS_DIR
    marker = directory / "last-success"
    notified = directory / "last-alert"
    if any(path.is_file() and path.read_text().strip() == week for path in (marker, notified)):
        return
    if now.weekday() == 0 and now.hour < 13:
        return
    if dry_run:
        print(f"Would report missing weekly Telegram delivery for {week}")
        return
    run([
        "sudo", "-n", "bash", "-c",
        'source /usr/local/sbin/relay-alert-lib.sh; relay_send_alert "$1" "$2" "$3"',
        "weekly-status", "dev@dtcdev.click", "[weekly-contabo-report] Missing Telegram report",
        f"No Telegram confirmation for {week} by the Monday 13:00 Europe/Berlin deadline. "
        "Check the weekly Contabo report cron on Hetzner and the Dapier workflow run history.",
    ])
    notified.write_text(week + "\n")
    print(f"Dead-man alert sent for {week}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--send", type=Path, metavar="TOKEN_FILE")
    modes.add_argument("--deadman", metavar="FIRST_ISO_WEEK")
    modes.add_argument("--postgres", action="store_true", help=argparse.SUPPRESS)
    modes.add_argument("--host-alerts", choices=("contabo-a", "contabo-b"), help=argparse.SUPPRESS)
    parser.add_argument("--since", type=float)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true", help="Show the Dapier payload without sending")
    args = parser.parse_args()
    now = datetime.now(BERLIN)
    if args.deadman:
        deadman(now, args.deadman, args.dry_run)
        return
    if args.postgres:
        print(json.dumps(postgres()))
        return
    start = args.since if args.since is not None else (now.astimezone(UTC) - timedelta(days=7)).timestamp()
    if args.host_alerts:
        print(json.dumps(host_alerts(args.host_alerts, start)))
        return
    source = Path(__file__).read_text()
    errors = []
    try:
        backups = json.loads(ssh("contabo-b", "sudo -n python3 - --postgres", data=source, timeout=105))
    except (subprocess.SubprocessError, ValueError):
        backups = {}
        errors.append("PostgreSQL/S3")
    try:
        backups["website"] = json.loads(ssh(
            "contabo-c", "sudo -n /usr/local/sbin/website-backup-s3", timeout=50,
        ))
    except (OSError, subprocess.SubprocessError, ValueError):
        errors.append("Website S3 probe")
    try:
        metrics = vm_alerts(start)
    except (subprocess.SubprocessError, ValueError, KeyError):
        metrics = {}
        errors.append("VictoriaMetrics alerts")
    monitors, log_errors = host_alerts("local", start)
    errors.extend(log_errors)
    for host in ("contabo-a", "contabo-b"):
        try:
            counts, log_errors = json.loads(ssh(
                host, f"sudo -n python3 - --host-alerts {host} --since {start}", data=source,
            ))
            monitors.update({f"{host[-1].upper()}/{key}": val for key, val in counts.items()})
            errors.extend(log_errors)
        except (subprocess.SubprocessError, ValueError):
            errors.append(f"{host} monitor logs")
    message = report(datetime.now(BERLIN), backups, metrics, monitors, errors)
    if args.json:
        print(json.dumps({"week": week_id(now), "text": message}, ensure_ascii=False))
    elif args.send and not args.dry_run:
        if len(message) > 4000:
            raise ValueError("weekly message exceeds 4000 characters")
        deliver(args.send, week_id(now), message)
    else:
        print(message)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"weekly Contabo report: {type(error).__name__}: {error}", file=sys.stderr)
        sys.exit(1)
