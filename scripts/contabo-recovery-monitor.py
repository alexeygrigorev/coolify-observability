#!/usr/bin/env python3
"""Independent checks for recoverability, Alertmanager SES, and public sites."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.policy import SMTP
import html
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import smtplib
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.request import urlopen
from zoneinfo import ZoneInfo


HOME = Path.home()
STATE = HOME / ".local/state/contabo-recovery-monitor"
WEEKLY = HOME / ".local/bin/weekly-contabo-report"
OPS = "dev@dtcdev.click"
SENDER = "alerts@dtcdev.click"
SIMULATOR = "success@simulator.amazonses.com"
STACKS = ("pg-shared", "pg-relay")
DATABASES = ("CMP", "AISHL", "Website", "Relay")
PUBLIC = (
    "https://courses.datatalks.club/",
    "https://dev.courses.datatalks.club/",
    "https://datatalks.club/",
    "https://aishippinglabs.com/ping",
    "https://www.aishippinglabs.com/ping",
    "https://dev.aishippinglabs.com/ping",
)
STALE = {"public": 15 * 60, "recovery": 40 * 60, "archive": 27 * 3600,
         "smtp": 3 * 3600, "pitr": 8 * 86400}
DUMP_MAX_AGE = 36 * 3600
DUMP_UPLOAD_GRACE = 10 * 60
REPEAT = 6 * 3600


def command(args, data=None, timeout=45):
    return subprocess.run(
        args, input=data, capture_output=True, check=True, timeout=timeout,
    ).stdout


def ssh(host, remote, data=None, timeout=45):
    return command(
        ["ssh", "-oBatchMode=yes", "-oConnectTimeout=8", host, remote], data, timeout,
    )


def local_state(name):
    return STATE / f"{name}.json"


def read_state(name):
    try:
        return json.loads(local_state(name).read_text())
    except FileNotFoundError:
        return {}


def save_state(name, data):
    temp = STATE / f".{name}-{os.getpid()}"
    temp.write_text(json.dumps(data))
    temp.replace(local_state(name))


def _linkify_line(line):
    url_re = re.compile(r'https?://[^\s<>"]+')
    parts = []
    pos = 0
    for match in url_re.finditer(line):
        start, end = match.span()
        if start > pos:
            parts.append(html.escape(line[pos:start], quote=False))
        url = match.group(0)
        trailing = ""
        while url and url[-1] in ".,;:!?)":
            if url[-1] == ")" and url.count("(") >= url.count(")"):
                break
            trailing = url[-1] + trailing
            url = url[:-1]
        if url:
            parts.append(f'<a href="{html.escape(url, quote=True)}">{html.escape(url, quote=False)}</a>')
        if trailing:
            parts.append(html.escape(trailing, quote=False))
        pos = end
    if pos < len(line):
        parts.append(html.escape(line[pos:], quote=False))
    return "".join(parts)


def plain_text_to_html(text):
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not normalized.strip():
        return "<p></p>"
    paragraphs = re.split(r"\n[ \t]*\n+", normalized)
    return "\n".join(
        "<p>" + "<br>".join(_linkify_line(line) for line in para.split("\n")) + "</p>"
        for para in paragraphs
    )


def notify(subject, body):
    relay = 'source /usr/local/sbin/relay-alert-lib.sh; relay_send_alert "$1" "$2" "$3"'
    for launcher in (["bash", "-c"], ["sudo", "-n", "bash", "-c"]):
        try:
            command([*launcher, relay, "contabo-monitor", OPS, subject, body], timeout=20)
            return "Relay"
        except (OSError, subprocess.SubprocessError):
            continue
    message = EmailMessage(policy=SMTP)
    message["From"] = SENDER
    message["To"] = OPS
    message["Subject"] = subject
    message.set_content(body)
    message.add_alternative(plain_text_to_html(body), subtype="html")
    send = ["msmtp", "--account=alerts", "--", OPS]
    try:
        command(send, message.as_bytes(), timeout=20)
    except (OSError, subprocess.SubprocessError):
        command(["sudo", "-n", *send], message.as_bytes(), timeout=20)
    return "direct SMTP"


def process(mode, failures, dry_run, now):
    state = read_state(mode)
    streak = {check: state.get("streak", {}).get(check, 0) + 1 for check in failures}
    minimum = 2 if mode == "public" else 1
    current = sorted(check for check, count in streak.items() if count >= minimum)
    last = state.get("notified", [])
    lines = [f"{key}: {message}" for key, message in sorted(failures.items())]
    if dry_run:
        print("\n".join(lines) if lines else f"{mode}: all checks passed")
        return
    state["streak"] = streak
    try:
        if current != last or (current and now - state.get("sent", 0) >= REPEAT):
            status = "FAIL" if current else "RECOVERED"
            transport = notify(
                f"[contabo-monitor] {status} {mode}",
                "\n".join(f"{name}: {failures[name]}" for name in current)
                if current else f"All {mode} checks are passing again.",
            )
            print(f"{status} {mode} via {transport}")
            state.update(notified=current, sent=now)
    finally:
        save_state(mode, state)
    print("\n".join(lines) if lines else f"{mode}: all checks passed")


def check_public():
    def probe(url):
        try:
            result = command([
                "curl", "--silent", "--show-error", "--proto", "=https",
                "--connect-timeout", "5", "--max-time", "10",
                "--output", "/dev/null", "--write-out", "%{http_code}", url,
            ], timeout=12).decode()
            return url, None if 200 <= int(result) < 400 else f"HTTP {result}"
        except subprocess.CalledProcessError as exc:
            if exc.returncode == 6:
                return url, "Monitor misconfiguration: hostname does not resolve"
            return url, "HTTPS or response timeout"
        except (OSError, subprocess.SubprocessError, ValueError):
            return url, "HTTPS or response timeout"
    with ThreadPoolExecutor(max_workers=len(PUBLIC)) as pool:
        return {url: error for url, error in pool.map(probe, PUBLIC) if error}


def expected_weekly_attempt(now):
    local = datetime.fromtimestamp(now, ZoneInfo("Europe/Berlin"))
    sunday = (local - timedelta(days=(local.weekday() + 1) % 7)).replace(
        hour=4, minute=30, second=0, microsecond=0,
    )
    if local < sunday + timedelta(hours=2):
        sunday -= timedelta(days=7)
    return sunday.timestamp()


def check_dump(latest, confirmed, now):
    if not latest:
        return "Latest local dump must be under 36h old with the same nonzero size in S3"
    mtime, size, remote_size = latest
    if size and size == remote_size:
        if mtime < now - DUMP_MAX_AGE:
            return "Latest local dump must be under 36h old with the same nonzero size in S3"
        return None
    if now - mtime > DUMP_UPLOAD_GRACE:
        return "Latest local dump is unconfirmed in S3 past the 10m upload grace window"
    if not confirmed:
        return "Latest local dump must be under 36h old with the same nonzero size in S3"
    conf_mtime, conf_size, conf_remote = confirmed
    if conf_mtime < now - DUMP_MAX_AGE or not conf_size or conf_size != conf_remote:
        return "Latest local dump is unconfirmed in S3 and last confirmed dump is stale or invalid"
    return None


def check_recovery(now):
    failures = {}
    try:
        data = json.loads(ssh(
            "contabo-b", "sudo -n python3 - --postgres", WEEKLY.read_bytes(), timeout=110,
        ))
        for db in DATABASES:
            entry = data.get("dumps", {}).get(db)
            confirmed = data.get("confirmed_dumps", {}).get(db)
            issue = check_dump(entry, confirmed, now)
            if issue:
                failures[f"dump {db}"] = issue
        for stack in STACKS:
            entry = data.get("wal", {}).get(stack)
            if not entry or entry[0] < now - 20 * 60 or not entry[1]:
                failures[f"WAL {stack}"] = "Latest uploaded WAL must be under 20m old and present in S3"
    except (OSError, ValueError, subprocess.SubprocessError):
        failures["backup source"] = "Unable to verify production dumps and WAL on the backup host"
    directory = HOME / ".local/state/dr-fast-pg-raise"
    try:
        attempt = dict(line.split("=", 1) for line in (directory / "last.env").read_text().splitlines())
        success = dict(line.split("=", 1) for line in (directory / "last_success.env").read_text().splitlines())
        if attempt.get("LAST_RESULT") != "pass":
            failures["weekly drill result"] = "Latest restore did not pass"
        if int(attempt["LAST_RUN"]) < expected_weekly_attempt(now):
            failures["weekly drill schedule"] = "No completed attempt since Sunday's 04:30 Berlin schedule"
        if now - int(success["LAST_SUCCESS"]) > 8 * 86400:
            failures["weekly drill age"] = "No successful four-database restore within 8 days"
    except (OSError, KeyError, ValueError):
        failures["weekly drill state"] = "Restore drill result or success marker unavailable"
    return failures


def wal_ordinal(name):
    return int(name[8:16], 16) * 256 + int(name[16:24], 16)


def check_wal_names(start, names):
    """Production archives use 16 MiB segments on a single timeline."""
    start_timeline = start[:8]
    first = wal_ordinal(start)
    if any(name[:8] != start_timeline for name in names if name >= start):
        return "WAL timeline changed; the current replay runbook needs a new base"
    indexes = {wal_ordinal(name) for name in names if name[:8] == start_timeline and name >= start}
    if not indexes or first not in indexes:
        return "S3 archive does not include the base WAL segment"
    if max(indexes) - first + 1 != len(indexes):
        return "S3 archive has at least one missing segment after the base"
    return None


def check_pitr():
    """Replay the latest physical mirror through the first normal rollover."""
    mirror = HOME / "storagebox/backups/s3/coolify/postgres"
    replay = "/usr/local/lib/dr-fast-pg-raise/backups/coolify-pg-replay.sh"
    scratch = Path("/data/tmp")
    if shutil.disk_usage(scratch).free < 24 * 1024**3:
        return {"PITR scratch": "Less than 24 GiB free on the recovery host"}
    failures = {}
    for stack in STACKS:
        try:
            root = mirror / stack
            base = max((root / "base").glob(f"*/*/*/{stack}-base-*.tar.gz"))
            if time.time() - base.stat().st_mtime > 8 * 86400:
                raise ValueError("physical mirror base is stale")
            bundle = base.with_name(base.name.replace(f"{stack}-base-", f"{stack}-pg_wal-"))
            with tarfile.open(bundle, "r:gz") as tar:
                start = min(member.name for member in tar if re.fullmatch(r"[0-9A-F]{24}", member.name))
            first = wal_ordinal(start)
            last = (first // 256 + 1) * 256 + 3
            paths = {
                wal_ordinal(path.stem): path for path in (root / "wal").glob("*/*/*/*.gz")
                if re.fullmatch(r"[0-9A-F]{24}", path.stem) and path.stem[:8] == start[:8]
                and first <= wal_ordinal(path.stem) <= last
            }
            if len(paths) != last - first + 1:
                raise ValueError("physical mirror cannot stage WAL through the next rollover")
            with tempfile.TemporaryDirectory(prefix="pitr-check-", dir=scratch) as temporary:
                wal = Path(temporary) / "wal"
                wal.mkdir()
                for path in paths.values():
                    shutil.copyfile(path, wal / path.name)
                work = Path(temporary) / "replay"
                env = {**os.environ, "WORKDIR": str(work), "REPLAY_TIMEOUT": "900"}
                start_time = time.monotonic()
                result = subprocess.run(
                    [replay, "--mode", "pitr", "--stack", stack, "--db-user", "pgadmin",
                     "--base", str(base), "--base-wal", str(bundle), "--wal-dir", str(wal)],
                    env=env, capture_output=True, text=True, timeout=1500,
                )
                if result.returncode != 0 or "replay reached the last staged WAL segment" not in result.stdout:
                    summary = next((line.partition("ERROR: ")[2] for line in reversed(result.stdout.splitlines())
                                    if "ERROR: " in line), "Replay did not reach the final staged segment")
                    raise ValueError(summary)
                print(f"{stack}: restored through rollover ({len(paths)} segments, {time.monotonic() - start_time:.0f}s)")
        except ValueError as exc:
            failures[stack] = str(exc) or "PITR validation failed"
        except (OSError, subprocess.SubprocessError, tarfile.TarError) as exc:
            failures[stack] = f"PITR inputs or replay unavailable ({type(exc).__name__})"
    return failures


def archive_outputs():
    bucket = os.environ["S3_BUCKET"]
    prefix = os.environ.get("S3_PREFIX", "coolify/postgres").rstrip("/")
    now = datetime.now(timezone.utc)
    earliest = now - timedelta(days=10)

    def listing(path):
        return json.loads(command([
            "aws", "s3api", "list-objects-v2", "--bucket", bucket,
            "--prefix", path + "/", "--start-after", f"{path}/{earliest:%Y/%m/%d}/",
            "--query", "Contents[].[Key,Size,LastModified]", "--output", "json",
        ], timeout=85)) or []

    failures = {}
    for stack in STACKS:
        base = {key: (size, stamp) for key, size, stamp in listing(f"{prefix}/{stack}/base") if size}
        pattern = re.compile(rf"/{stack}-base-(.+)\.tar\.gz$")
        matched = [key for key in base if pattern.search(key)]
        base_key = max(matched, default="")
        bundle = base_key.replace(f"/{stack}-base-", f"/{stack}-pg_wal-")
        if not base_key or bundle not in base:
            failures[stack] = "Missing physical base or its bundled WAL in S3"
            continue
        uploaded = datetime.fromisoformat(base[base_key][1].replace("Z", "+00:00"))
        if now - uploaded > timedelta(days=8):
            failures[stack] = "Latest paired physical base is older than 8 days"
            continue
        blob = command(["aws", "s3", "cp", f"s3://{bucket}/{bundle}", "-", "--only-show-errors"], timeout=50)
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            members = [item for item in tar if re.fullmatch(r"[0-9A-F]{24}", item.name)]
        if not members or any(item.size != 16 * 1024**2 for item in members):
            failures[stack] = "Bundled WAL has no segments or a nonstandard production segment size"
            continue
        first = min(item.name for item in members)
        names = {Path(key).name.removesuffix(".gz") for key, size, _ in listing(f"{prefix}/{stack}/wal")
                 if size and re.fullmatch(r"[0-9A-F]{24}\.gz", Path(key).name)}
        issue = check_wal_names(first, names)
        if issue:
            failures[stack] = issue
    return failures


def smtp_probe(dry_run):
    # Run on contabo-a as root. Credentials stay in Alertmanager's local file.
    import yaml

    base = "http://127.0.0.1:9093"
    with urlopen(base + "/-/ready", timeout=8) as response:
        if response.status != 200:
            raise ValueError("Alertmanager is not ready")
    with urlopen(base + "/metrics", timeout=8) as response:
        metrics = response.read().decode()
    if "alertmanager_config_last_reload_successful 1" not in metrics.splitlines():
        raise ValueError("Alertmanager config failed to reload")
    match = re.search(r'^alertmanager_notification_requests_failed_total\{integration="email"\} ([\deE.+-]+)$',
                      metrics, re.MULTILINE)
    if not match:
        raise ValueError("Alertmanager email failure counter missing")

    with open("/data/obs/alertmanager/alertmanager.yml") as stream:
        config = yaml.safe_load(stream)
    settings = config["global"]
    if settings["smtp_from"] != SENDER:
        raise ValueError("Alertmanager sender changed")
    receiving = {item["name"]: item.get("email_configs", []) for item in config["receivers"]}
    for name in ("prod-real", "dev-only"):
        configs = receiving.get(name, [])
        if len(configs) != 1 or configs[0]["to"] != OPS or any(
            key in configs[0] for key in ("from", "smarthost", "auth_username", "auth_password")
        ):
            raise ValueError("Alertmanager email has a different destination or transport")
    host, port = settings["smtp_smarthost"].rsplit(":", 1)
    with smtplib.SMTP(host, int(port), timeout=15) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        smtp.login(settings["smtp_auth_username"], settings["smtp_auth_password"])
        if smtp.mail(SENDER)[0] != 250 or smtp.rcpt(OPS)[0] != 250:
            raise ValueError("SES rejected the production alert envelope")
        smtp.rset()
        if not dry_run:
            message = EmailMessage(policy=SMTP)
            message["From"], message["To"] = SENDER, SIMULATOR
            message["Subject"] = "Alertmanager SES delivery check"
            probe_body = "Automated check addressed only to the AWS mailbox simulator."
            message.set_content(probe_body)
            message.add_alternative(plain_text_to_html(probe_body), subtype="html")
            if smtp.mail(SENDER)[0] != 250 or smtp.rcpt(SIMULATOR)[0] != 250 or smtp.data(message.as_bytes())[0] != 250:
                raise ValueError("SES rejected the mailbox simulator message")
    return float(match[1])


def heartbeat(mode):
    ssh("contabo-a", f"touch {shlex.quote(str(STATE / (mode + '.heartbeat')))}")


def watch(now):
    failures = {}
    for name, limit in STALE.items():
        mark = STATE / f"{name}.heartbeat"
        if not mark.is_file() or now - mark.stat().st_mtime > limit:
            failures[name] = f"Hetzner has missed this check for over {limit // 60} minutes"
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=(*STALE, "watch", "archive-data", "smtp-data"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    mode = args.mode
    if mode == "archive-data":
        print(json.dumps(archive_outputs()))
        return
    if mode == "smtp-data":
        print(json.dumps(smtp_probe(args.dry_run)))
        return
    now = time.time()
    if mode == "public":
        failures = check_public()
    elif mode == "recovery":
        failures = check_recovery(now)
    elif mode == "watch":
        failures = watch(now)
    elif mode == "pitr":
        failures = check_pitr()
    else:
        try:
            source = Path(__file__).read_bytes()
            if mode == "archive":
                remote = "sudo -n bash -c 'set -a; source /etc/coolify-pg-dump.env; set +a; exec python3 - archive-data'"
                failures = json.loads(ssh("contabo-b", remote, source, timeout=270))
            else:
                remote = "sudo -n python3 - smtp-data"
                if args.dry_run:
                    remote += " --dry-run"
                count = json.loads(ssh("contabo-a", remote, source, timeout=55))
                previous = read_state("smtp-counter").get("count")
                failures = {}
                if previous is not None and count > previous:
                    failures["Alertmanager SMTP errors"] = f"{int(count - previous)} new failed email requests"
        except (OSError, ValueError, subprocess.SubprocessError):
            failures = {mode: "Unable to verify source; inspect scheduled check and source host"}
    process(mode, failures, args.dry_run, now)
    if mode == "smtp" and not args.dry_run and "smtp" not in failures:
        save_state("smtp-counter", {"count": count})
    if not args.dry_run and mode in STALE:
        heartbeat(mode)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, smtplib.SMTPException) as exc:
        print(f"contabo-recovery-monitor failed ({type(exc).__name__})", file=sys.stderr)
        sys.exit(1)
