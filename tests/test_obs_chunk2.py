"""Chunk 2 (t4280u, GAP-03/04/05/06/13, N1-N4): cross-app UF 5xx, generalized
zero-healthy-backend + catchall burst, contabo-b cAdvisor fix, 9-app blackbox
TLS, disk (host, device) dedup + inhibition, CPU retune, wake/drill subjects.

Unit tests (no_drill_stack) assert rule/config shape; Docker tests (drill_stack)
exercise the new LogsQL/PromQL against real VictoriaLogs/VictoriaMetrics.
Flap hold / 5m-green recovery are covered by for:/keep_firing_for: assertions
here plus the live ops-only drill=true proof in docs/intake-99a0d2f3-evidence.md
(the test stack ships no vmalert, same as the sibling UF suite).
"""
from __future__ import annotations

import json
from pathlib import Path
import time

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
RULES_VL = ROOT / "configs" / "vmalert" / "rules-vl.yml"
RULES_VM = ROOT / "configs" / "vmalert" / "rules-vm.yml"
PROMETHEUS = ROOT / "configs" / "vm" / "prometheus.yml"
BLACKBOX = ROOT / "configs" / "blackbox" / "blackbox.yml"
ALERTMANAGER = ROOT / "configs" / "alertmanager" / "alertmanager.yml.template"
CADVISOR_COMPOSE = ROOT / "docker-compose.cadvisor.yml"

unit = pytest.mark.no_drill_stack

APP_HASHES = {
    "website": ("nax9srpks6z7w1jgpebiuwuo", "d18vjytnnuq6xyzi71ulnnhk"),
    "aisl": ("w3mxfr6wzjnpg3hqaw3y0obq",),
    "relay": ("oascx5kjeimc0ivpttag9z3q",),
    "slack-mod-app": ("hrnxnzjrogoulxzotrymwjx4",),
    "dapier": ("dapier@file", "dapier-dapier-api-"),
}


def _vl_groups():
    data = yaml.safe_load(RULES_VL.read_text())
    return {group["name"]: group for group in data["groups"]}


def _vm_rules():
    data = yaml.safe_load(RULES_VM.read_text())
    return {
        rule["alert"]: rule
        for group in data["groups"]
        for rule in group.get("rules", [])
        if "alert" in rule
    }


def _rule_by_name(group, alert_name):
    return next(rule for rule in group["rules"] if rule.get("alert") == alert_name)


@unit
def test_vl_cross_app_user_flow_shape():
    group = _vl_groups()["obs-uf-user-flows"]
    assert group["type"] == "vlogs"
    assert group["interval"] == "5m"

    uf = _rule_by_name(group, "UF_user_flow_5xx")
    assert uf["labels"] == {"severity": "critical", "class": "UF", "user_facing": "true"}
    expr = uf["expr"]
    # Traefik access-log source shared by all 5 apps, numeric 5xx window.
    for needle in ("traefik_access", "status:>=500", "status:<600"):
        assert needle in expr, needle
    # All four request hosts covered.
    for host in (
        r"^(www\\.)?datatalks\\.club$",
        r"^(www\\.)?aishippinglabs\\.com$",
        r"^relay\\.datatalks\\.club$",
        r"^mod\\.dtcdev\\.click$",
    ):
        assert host in expr, host
    # Critical paths per app (website/CMP apex, AISL, Relay, mod).
    for needle in (
        "/courses/register/",
        "/accounts/signup",
        "/accounts/login",
        "/academy/",
        "/events/",
        "homework|project|review|submit|enroll",
        "/webhooks/stripe",
        "/api/v1/transactional",
        "campaigns",
        "/api/v1/(reports|observations|deleted-messages|ban-requests)",
        '"^/$"',
    ):
        assert needle in expr, needle
    # App + flow taxonomy.
    for flow in (
        "courses_register_finish",
        "cmp_submit",
        "auth_login",
        "aisl_payment",
        "aisl_stripe_webhook",
        "relay_transactional",
        "relay_campaign_send",
        "relay_unsubscribe",
        "mod_api",
        "mod_home",
        "unmapped_critical",
        '"website"',
        '"aisl"',
        '"relay"',
        '"slack-mod-app"',
    ):
        assert flow in expr, flow
    assert "stats by (host, app, flow, drill)" in expr
    assert "err_count:>=3" in expr
    # Mapping order: specific app paths must precede the generic ^/api/.*
    # catch-all, otherwise mod/relay API paths mislabel as cmp_api.
    assert expr.index('"mod_api"') < expr.index('"cmp_api"')
    assert expr.index('"relay_transactional"') < expr.index('"cmp_api"')

    summary = uf["annotations"]["summary"]
    description = uf["annotations"]["description"]
    assert "{{ $labels.app }}" in summary and "{{ $labels.flow }}" in summary
    assert "{{ $value }}" in summary
    for forbidden in ("$labels.raw_path", "$labels.request_path", "token="):
        assert forbidden not in summary and forbidden not in description


@unit
def test_vl_app_5xx_any_shape():
    group = _vl_groups()["obs-uf-user-flows"]
    # Renamed from UF_site_5xx_any: same >=10 backstop, now cross-app.
    assert "UF_app_5xx_any" in {r.get("alert") for r in group["rules"]}
    assert "UF_site_5xx_any" not in {r.get("alert") for r in group["rules"]}
    site = _rule_by_name(group, "UF_app_5xx_any")
    assert site["labels"] == {"severity": "critical", "class": "UF", "user_facing": "true"}
    assert "stats by (host, app, drill)" in site["expr"]
    assert "err_count:>=10" in site["expr"]


@unit
def test_vm_generalized_no_healthy_backend_and_catchall():
    raw_vm = RULES_VM.read_text()
    assert "F4_all_backends_down" in raw_vm and "blind spot" in raw_vm.lower()

    rules = _vm_rules()
    # Website-only sibling rule stays intact (a3464663: for 3m with guards).
    assert rules["F4_no_healthy_backend"]["for"] == "3m"
    assert rules["F4_no_healthy_backend"]["labels"]["user_facing"] == "true"

    rule = rules["F4_prod_service_no_healthy_backend"]
    assert rule["for"] == "3m"
    assert rule["keep_firing_for"] == "5m"
    assert rule["labels"] == {"severity": "critical", "class": "F4", "user_facing": "true"}
    expr = rule["expr"]
    assert "9gqubsq4lxubaxm27v1mtq9u" not in expr
    assert "retired-cmp-unmatched@file" in rules["F4_5xx_rate_high"]["expr"]
    assert "catchall@file" in rules["F4_5xx_rate_high"]["expr"]
    assert "contabo-b-bare-origin(-http)?@file" in rules["F4_5xx_rate_high"]["expr"]
    assert "contabo-ci-2-bare-origin(-http)?@file" in rules["F4_5xx_rate_high"]["expr"]
    for app, hashes in APP_HASHES.items():
        assert f'"app", "{app}"' in expr, app
        for h in hashes:
            assert h in expr, h
    for needle in (
        "increase(traefik_router_requests_total",
        "[30m]",
        "container_health_state",
        "unless on (host, app, drill)",
        "traefik_service_server_up",
        'up{job="cadvisor"}',
        "label_replace",
    ):
        assert needle in expr, needle
    assert "{{ $labels.app }}" in rule["annotations"]["summary"]

    burst = rules["F4_catchall_503_burst"]
    assert burst["for"] == "1m"
    assert burst["keep_firing_for"] == "5m"
    assert burst["labels"] == {"severity": "warning", "class": "F4"}
    assert 'router="catchall@file"' in burst["expr"]
    assert "502|503|504" in burst["expr"]
    assert "> 3" in burst["expr"]


@unit
def test_a1_two_minute_backup_to_prod_real():
    rules = _vm_rules()
    real = rules["A1_https_down"]
    assert real["expr"] == 'probe_success{job=~"blackbox-https(-auth)?"} == 0'
    assert real["for"] == "2m"
    assert real["keep_firing_for"] == "5m"
    assert real["labels"] == {"severity": "critical", "class": "A1", "user_facing": "true"}

    config = yaml.safe_load(ALERTMANAGER.read_text())
    routes = config["route"]["routes"]
    assert not [r for r in routes if 'A1_https_down' in r["matchers"][0]]
    # a3464663: obs-log stays for the mail-less A5_cadvisor_signal_degraded
    # inhibit source; A1 itself pages prod-real (asserted below).
    receivers = {r["name"]: r for r in config["receivers"]}
    assert not receivers["obs-log"].get("email_configs")

    scrape = yaml.safe_load(PROMETHEUS.read_text())["scrape_configs"]
    jobs = {job["job_name"]: job for job in scrape}
    targets = {
        target
        for job in (jobs["blackbox-https"], jobs["blackbox-https-auth"])
        for static in job["static_configs"]
        for target in static["targets"]
    }
    for expected in (
        "https://datatalks.club/",
        "https://relay.datatalks.club/health/",
        "https://aishippinglabs.com/ping",
        "https://ops.dtcdev.click/api/health",
        "https://dapier.dtcdev.click/health",
        "https://hub.dtcdev.click/health",
        "https://certificate.datatalks.club/index.html",
        "https://mod.dtcdev.click/",
    ):
        assert expected in targets, expected
    assert not [t for t in targets if "prod.datatalks.club" in t or "courses.datatalks.club" in t]
    assert jobs["blackbox-https"]["params"] == {"module": ["http_2xx"]}
    assert jobs["blackbox-https-auth"]["params"] == {"module": ["http_2xx_or_auth_redirect"]}

    modules = yaml.safe_load(BLACKBOX.read_text())["modules"]
    assert 401 in modules["http_2xx_or_auth_redirect"]["http"]["valid_status_codes"]
    assert 302 in modules["http_2xx"]["http"]["valid_status_codes"]


@unit
def test_cadvisor_scrape_fix_and_monitoring_gap():
    scrape = yaml.safe_load(PROMETHEUS.read_text())["scrape_configs"]
    cadvisor = next(job for job in scrape if job["job_name"] == "cadvisor")
    assert cadvisor["scrape_interval"] == "30s"
    assert cadvisor["scrape_timeout"] == "25s"

    service = yaml.safe_load(CADVISOR_COMPOSE.read_text())["services"]["cadvisor"]
    assert service["init"] is True
    assert service["healthcheck"]["interval"] == "60s"
    command = " ".join(service["command"])
    for flag in (
        "--docker_only=true",
        "--store_container_labels=false",
        "--housekeeping_interval=20s",
        "--max_housekeeping_interval=30s",
        "--disable_metrics=",
        "percpu",
        "tcp",
        "udp",
        "diskIO",
        "hugetlb",
        "referenced_memory",
    ):
        assert flag in command, flag

    rules = _vm_rules()
    assert rules["A5_cadvisor_down"]["for"] == "5m"
    assert rules["A5_cadvisor_down"]["keep_firing_for"] == "5m"


@unit
def test_disk_device_dedup_and_cpu_retune():
    rules = _vm_rules()
    for alert in (
        "A2_disk_warn",
        "A2_disk_crit",
        "A2_disk_fill_6h",
        "A2_disk_fill_predict",
        "A2_disk_inodes_warn",
        "A2_disk_inodes_crit",
    ):
        expr = rules[alert]["expr"]
        assert "min by (host, device)" in expr, alert
        assert 'host="' not in expr and "host:" not in expr, alert
        annotations = rules[alert]["annotations"]
        assert "{{ $labels.device }}" in annotations["summary"], alert
        assert "{{ $labels.mountpoint }}" not in annotations["summary"], alert
    crit = rules["A2_disk_crit"]["expr"]
    for needle in ("0.08", "0.10", "ALERTS", "and on (host, device)"):
        assert needle in crit, needle

    cpu = rules["F4_cpu_pressure_high"]
    assert cpu["for"] == "15m"
    assert "> 0.65" in cpu["expr"] and "> 0.50" in cpu["expr"]
    assert "ALERTS" in cpu["expr"]


@unit
def test_inhibit_rules_and_wake_drill_subjects():
    config = yaml.safe_load(ALERTMANAGER.read_text())
    inhibits = config.get("inhibit_rules", [])
    pairs = {
        (tuple(i["source_matchers"]), tuple(i["target_matchers"]), tuple(i["equal"]))
        for i in inhibits
    }
    assert (('severity="critical"',), ('severity="warning"',), ("host", "device")) in pairs
    assert (('severity="critical"',), ('severity="warning"',), ("host", "service")) in pairs

    receivers = {r["name"]: r for r in config["receivers"]}
    prod_subject = receivers["prod-real"]["email_configs"][0]["headers"]["Subject"]
    assert "USER-FACING" in prod_subject and "OUTAGE" in prod_subject
    assert 'user_facing' in prod_subject
    dev_subject = receivers["dev-only"]["email_configs"][0]["headers"]["Subject"]
    assert "OBS DRILL" in dev_subject and "drill" in dev_subject


@unit
def test_node_exporter_absent_all_hosts():
    rules = _vm_rules()
    data = yaml.safe_load(RULES_VM.read_text())
    hosts = {
        rule["labels"]["host"]
        for group in data["groups"]
        for rule in group.get("rules", [])
        if rule.get("alert") == "A2_node_exporter_absent"
    }
    assert hosts == {"contabo-ci", "contabo-b", "hetzner", "agent-hub-vm"}


def _inject_vl(lines):
    from conftest import execute

    payload = "\n".join(json.dumps(line) for line in lines) + "\n"
    execute(
        "drill-alerter",
        "import urllib.request; "
        f"req = urllib.request.Request('http://victoria-logs:9428/insert/jsonline', "
        f"data={payload!r}.encode(), headers={{'Content-Type': 'application/stream+json'}}); "
        "urllib.request.urlopen(req, timeout=5).read()",
    )


def _query_vl(expr):
    from conftest import execute

    out = execute(
        "drill-alerter",
        "import urllib.request, urllib.parse; "
        f"data = urllib.parse.urlencode({{'query': {expr!r}}}).encode(); "
        "print(urllib.request.urlopen('http://victoria-logs:9428/select/logsql/query', data=data, timeout=5).read().decode())",
    ).strip()
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def _push_vm(lines_text):
    from conftest import execute

    execute(
        "drill-alerter",
        "import urllib.request; "
        f"req = urllib.request.Request('http://victoria-metrics:8428/api/v1/import/prometheus', "
        f"data={lines_text!r}.encode()); "
        "urllib.request.urlopen(req, timeout=5).read()",
    )


def _query_vm(expr):
    from conftest import execute

    raw = execute(
        "drill-alerter",
        "import urllib.request, urllib.parse; "
        f"data = urllib.parse.urlencode({{'query': {expr!r}}}).encode(); "
        "print(urllib.request.urlopen('http://victoria-metrics:8428/api/v1/query', data=data, timeout=5).read().decode())",
    )
    return json.loads(raw)["data"]["result"]


def _rule_expr(group_name, alert_name):
    groups = yaml.safe_load(RULES_VL.read_text())["groups"]
    group = next(g for g in groups if g["name"] == group_name)
    rule = next(r for r in group["rules"] if r.get("alert") == alert_name)
    return "_time:5m " + " ".join(line.strip() for line in rule["expr"].splitlines())


def _traefik_log(path, host_header, status, drill="true"):
    return {
        "_msg": "traefik_access",
        "host": "drill-host",
        "container_name": "coolify-proxy",
        "request_host": host_header,
        "request_path": path,
        "status": status,
        "client_host": "203.0.113.7",
        "drill": drill,
    }


def test_docker_drill_cross_app_user_flow_trigger_and_sub_threshold(drill_stack):
    from conftest import eventually

    uf_expr = _rule_expr("obs-uf-user-flows", "UF_user_flow_5xx")
    # Sub-threshold: 2 CMP homework-submit 500s must not fire.
    _inject_vl([_traefik_log("/courses/mlops/homework/submit", "datatalks.club", 500) for _ in range(2)])
    time.sleep(2)
    assert _query_vl(uf_expr) == []
    # 3rd CMP error plus 3 AISL Stripe-webhook errors: both flows fire.
    _inject_vl(
        [_traefik_log("/courses/mlops/homework/submit", "datatalks.club", 500)]
        + [_traefik_log("/webhooks/stripe", "aishippinglabs.com", 500) for _ in range(3)]
    )

    def _flows():
        rows = [r for r in _query_vl(uf_expr) if r.get("drill") == "true"]
        by_flow = {r["flow"]: r for r in rows}
        if "cmp_submit" in by_flow and "aisl_stripe_webhook" in by_flow:
            return by_flow
        return None

    by_flow = eventually(_flows, timeout=20)
    assert by_flow["cmp_submit"]["app"] == "website"  # apex host; cmp_* flow names CMP
    assert by_flow["cmp_submit"]["host"] == "drill-host"
    assert by_flow["aisl_stripe_webhook"]["app"] == "aisl"
    assert int(by_flow["cmp_submit"]["err_count"]) >= 3


def test_docker_drill_relay_mod_and_drill_isolation(drill_stack):
    from conftest import eventually

    uf_expr = _rule_expr("obs-uf-user-flows", "UF_user_flow_5xx")
    app_expr = _rule_expr("obs-uf-user-flows", "UF_app_5xx_any")
    _inject_vl(
        [_traefik_log("/api/v1/transactional", "relay.datatalks.club", 503) for _ in range(3)]
        + [_traefik_log("/api/v1/reports", "mod.dtcdev.click", 500) for _ in range(3)]
        # Real (non-drill) lines: identical shape, must group separately.
        + [_traefik_log("/api/v1/transactional", "relay.datatalks.club", 500, drill="false") for _ in range(3)]
    )

    def _flows():
        rows = [r for r in _query_vl(uf_expr) if r.get("drill") == "true"]
        by_flow = {r["flow"]: r for r in rows}
        if "relay_transactional" in by_flow and "mod_api" in by_flow:
            return by_flow
        return None

    by_flow = eventually(_flows, timeout=20)
    assert by_flow["relay_transactional"]["app"] == "relay"
    assert by_flow["mod_api"]["app"] == "slack-mod-app"
    real = [r for r in _query_vl(uf_expr) if r.get("drill") != "true"]
    assert {r.get("flow") for r in real} == {"relay_transactional"}
    assert all(r.get("drill") == "false" for r in real)
    # No (host, app) group reaches the >=10 any-app backstop.
    for row in _query_vl(app_expr):
        assert int(row["err_count"]) < 10


def test_docker_drill_f4_prod_service_and_catchall(drill_stack):
    from conftest import eventually

    rules = _vm_rules()
    prod_expr = rules["F4_prod_service_no_healthy_backend"]["expr"]
    burst_expr = rules["F4_catchall_503_burst"]["expr"]

    now_ms = int(time.time() * 1000)
    # The zero-healthy leg requires a live cadvisor scrape signal.
    _push_vm(
        f'up{{job="cadvisor",host="drill-host"}} 1 {now_ms - 120000}\n'
        f'up{{job="cadvisor",host="drill-host"}} 1 {now_ms - 45000}\n'
        f'up{{job="cadvisor",host="drill-host"}} 1 {now_ms}\n'
    )
    # Drill traffic on the Relay service hash with zero healthy drill containers.
    _push_vm(
        f'traefik_router_requests_total{{host="drill-host",router="origin-relaypub-allow-tls@file",'
        f'service="http-0-oascx5kjeimc0ivpttag9z3q-web-2567@docker",code="200",drill="true"}} 10 {now_ms - 120000}\n'
        f'traefik_router_requests_total{{host="drill-host",router="origin-relaypub-allow-tls@file",'
        f'service="http-0-oascx5kjeimc0ivpttag9z3q-web-2567@docker",code="200",drill="true"}} 25 {now_ms - 45000}\n'
        f'traefik_router_requests_total{{host="drill-host",router="origin-relaypub-allow-tls@file",'
        f'service="http-0-oascx5kjeimc0ivpttag9z3q-web-2567@docker",code="200",drill="true"}} 35 {now_ms}\n'
    )
    firing = eventually(
        lambda: [r for r in _query_vm(prod_expr) if r["metric"].get("drill") == "true"] or None,
        timeout=20,
    )
    assert firing[0]["metric"]["app"] == "relay"
    # A healthy drill container clears the leg.
    now_ms = int(time.time() * 1000)
    _push_vm(
        f'container_health_state{{host="drill-host",name="oascx5kjeimc0ivpttag9z3q",drill="true"}} 1 {now_ms - 45000}\n'
        f'container_health_state{{host="drill-host",name="oascx5kjeimc0ivpttag9z3q",drill="true"}} 1 {now_ms}\n'
    )
    eventually(
        lambda: [r for r in _query_vm(prod_expr) if r["metric"].get("drill") == "true"] == [],
        timeout=20,
    )

    # Catchall burst at ~4 rps 503s must fire; stopping clears it.
    now_ms = int(time.time() * 1000)
    series = "".join(
        f'traefik_router_requests_total{{host="drill-host",router="catchall@file",'
        f'code="503",drill="true"}} {i} {now_ms - 60000 + i * 250}\n'
        for i in range(1, 16)
    )
    _push_vm(series)
    burst = eventually(
        lambda: [r for r in _query_vm(burst_expr) if r["metric"].get("drill") == "true"] or None,
        timeout=20,
    )
    assert burst[0]["metric"] == {"host": "drill-host", "drill": "true"}


def test_docker_replay_f4_prod_obs_restart_shape(drill_stack):
    """Replay of the 2026-12-12 20:09-20:18Z false page shape for the
    generalized rule: traffic present, health absent/stale (cadvisor down),
    Traefik still serving -> must stay silent. Real outage (cadvisor up,
    Traefik pool gone, still zero healthy) -> must fire."""
    from conftest import eventually

    rules = _vm_rules()
    prod_expr = rules["F4_prod_service_no_healthy_backend"]["expr"]

    now_ms = int(time.time() * 1000)
    svc = "http-0-oascx5kjeimc0ivpttag9z3q-web-2567@docker"
    # Phase 1: obs-restart shape -> silent.
    _push_vm(
        f'traefik_router_requests_total{{host="replay-host",router="origin-relaypub-replay@file",'
        f'service="{svc}",code="200"}} 100 {now_ms - 600000}\n'
        f'traefik_router_requests_total{{host="replay-host",router="origin-relaypub-replay@file",'
        f'service="{svc}",code="200"}} 200 {now_ms - 300000}\n'
        f'traefik_router_requests_total{{host="replay-host",router="origin-relaypub-replay@file",'
        f'service="{svc}",code="200"}} 300 {now_ms}\n'
        f'up{{job="cadvisor",host="replay-host"}} 0 {now_ms - 300000}\n'
        f'up{{job="cadvisor",host="replay-host"}} 0 {now_ms}\n'
        f'traefik_service_server_up{{host="replay-host",service="{svc}"}} 1 {now_ms - 300000}\n'
        f'traefik_service_server_up{{host="replay-host",service="{svc}"}} 1 {now_ms}\n'
    )
    traffic_query = 'sum by (host) (increase(traefik_router_requests_total{host="replay-host"}[30m])) > 0'
    eventually(lambda: _query_vm(traffic_query) or None, timeout=20)
    time.sleep(2)
    assert [r for r in _query_vm(prod_expr) if r["metric"].get("host") == "replay-host"] == []

    # Phase 2: real outage -> fires.
    now_ms = int(time.time() * 1000)
    _push_vm(
        f'up{{job="cadvisor",host="replay-host"}} 1 {now_ms - 45000}\n'
        f'up{{job="cadvisor",host="replay-host"}} 1 {now_ms}\n'
        f'traefik_service_server_up{{host="replay-host",service="{svc}"}} 0 {now_ms - 45000}\n'
        f'traefik_service_server_up{{host="replay-host",service="{svc}"}} 0 {now_ms}\n'
        f'traefik_router_requests_total{{host="replay-host",router="origin-relaypub-replay@file",'
        f'service="{svc}",code="200"}} 400 {now_ms - 45000}\n'
        f'traefik_router_requests_total{{host="replay-host",router="origin-relaypub-replay@file",'
        f'service="{svc}",code="200"}} 450 {now_ms}\n'
    )
    firing = eventually(
        lambda: [r for r in _query_vm(prod_expr) if r["metric"].get("host") == "replay-host"] or None,
        timeout=20,
    )
    assert firing[0]["metric"]["app"] == "relay"
