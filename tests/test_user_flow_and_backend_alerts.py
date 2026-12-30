"""UF user-flow 5xx (VL) + F4_no_healthy_backend (VM) rule checks and Docker drills.

t4280u Chunk 2: UF rules now match the shared Traefik access logs
(message="traefik_access" with request_host/request_path/status) across all 5
Contabo web apps; UF_site_5xx_any is renamed UF_app_5xx_any. F4 sibling rules
are unchanged apart from the user_facing wake label.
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
ALERTMANAGER = ROOT / "configs" / "alertmanager" / "alertmanager.yml.template"


def _vl_groups():
    data = yaml.safe_load(RULES_VL.read_text())
    return {group["name"]: group for group in data["groups"]}


def _vm_groups():
    data = yaml.safe_load(RULES_VM.read_text())
    return {group["name"]: group for group in data["groups"]}


def _rule_by_name(group, alert_name):
    return next(rule for rule in group["rules"] if rule.get("alert") == alert_name)


@pytest.mark.no_drill_stack
def test_vl_user_flow_and_site_5xx_rules_shape():
    groups = _vl_groups()
    assert "obs-uf-user-flows" in groups
    group = groups["obs-uf-user-flows"]
    assert group["type"] == "vlogs"
    assert group["interval"] == "5m"

    uf = _rule_by_name(group, "UF_user_flow_5xx")
    assert uf["labels"] == {"severity": "critical", "class": "UF", "user_facing": "true"}
    expr = uf["expr"]
    for needle in (
        "traefik_access",
        "status:>=500",
        "datatalks\\\\.club",
        "aishippinglabs\\\\.com",
        "relay\\\\.datatalks\\\\.club",
        "mod\\\\.dtcdev\\\\.click",
        "/courses/register/",
        "/accounts/signup",
        "/accounts/login",
        "/webhooks/stripe",
        "/api/v1/transactional",
        "courses_register_finish",
        "stats by (host, app, flow, drill)",
        "err_count:>=3",
    ):
        assert needle in expr, f"UF_user_flow_5xx expr missing {needle!r}"

    # Annotations must include app/flow and count only (never raw path/token/email/query).
    summary = uf["annotations"]["summary"]
    description = uf["annotations"]["description"]
    assert "{{ $labels.app }}" in summary
    assert "{{ $labels.flow }}" in summary
    assert "{{ $value }}" in summary
    for forbidden in ("$labels.raw_path", "$labels.request_path", "$labels._msg", "token="):
        assert forbidden not in summary and forbidden not in description

    site = _rule_by_name(group, "UF_app_5xx_any")
    assert site["labels"] == {"severity": "critical", "class": "UF", "user_facing": "true"}
    assert "stats by (host, app, drill)" in site["expr"]
    assert "err_count:>=10" in site["expr"]


@pytest.mark.no_drill_stack
def test_vm_f4_no_healthy_backend_and_blind_spot_comment():
    raw_vm = RULES_VM.read_text()
    assert "F4_all_backends_down" in raw_vm
    assert "blind spot" in raw_vm.lower()
    assert "traefik_service_server_up" in raw_vm

    group = _vm_groups()["obs-f4-infra-health"]
    assert group["interval"] == "30s"

    # The generic backend rule still catches zero healthy servers for active apps.
    existing = _rule_by_name(group, "F4_all_backends_down")
    assert existing["expr"].startswith("max by (host, service) (traefik_service_server_up{service!~")
    assert existing["expr"].endswith(") == 0")
    assert "9gqubsq4lxubaxm27v1mtq9u" in existing["expr"]

    rule = _rule_by_name(group, "F4_no_healthy_backend")
    assert rule["for"] == "3m"
    assert rule["labels"] == {"severity": "critical", "class": "F4", "user_facing": "true"}
    expr = rule["expr"]
    assert "traefik_router_requests_total" in expr
    assert "container_health_state" in expr
    assert "nax9" in expr and "d18v" in expr
    assert "drill" in expr
    assert "> 0.5" in expr
    # a3464663 (2026-12-12): the zero-healthy leg must not fire on an
    # absent/stale health signal. Requires a live cadvisor scrape, vetoes
    # while Traefik reports any healthy website backend, and holds 3m.
    assert 'up{job="cadvisor"}' in expr
    assert "traefik_service_server_up" in expr


@pytest.mark.no_drill_stack
def test_uf_and_f4_routing_dev_only():
    config = yaml.safe_load(ALERTMANAGER.read_text())
    receivers = {r["name"]: r for r in config["receivers"]}
    for name in ("prod-real", "dev-only"):
        tos = [e["to"] for e in receivers[name]["email_configs"]]
        assert tos == ["dev@dtcdev.click"], f"{name} must send only to dev@dtcdev.click"
    drill_route = next(r for r in config["route"]["routes"] if 'drill="true"' in r["matchers"])
    assert drill_route["receiver"] == "dev-only"
    # Drill subjects carry the [OBS DRILL] isolation marker.
    dev_subject = receivers["dev-only"]["email_configs"][0]["headers"]["Subject"]
    assert "OBS DRILL" in dev_subject


@pytest.mark.no_drill_stack
def test_f4_zero_healthy_inhibited_while_cadvisor_down():
    # a3464663: obs-stack restarts must silence the zero-healthy page while
    # the container-metadata pipeline is down. The 5xx legs stay uninhibited.
    config = yaml.safe_load(ALERTMANAGER.read_text())
    rules = config.get("inhibit_rules") or []
    assert rules, "expected an A5_cadvisor_down -> F4 inhibit rule"
    match = next(
        r
        for r in rules
        if r.get("source_matchers") == ['alertname="A5_cadvisor_down"']
    )
    target = " ".join(match["target_matchers"])
    assert "F4_no_healthy_backend" in target
    assert match["equal"] == ["host"]
    assert "5xx" not in target and "catchall" not in target.lower()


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


def test_docker_drill_vl_user_flow_and_site_5xx(drill_stack):
    """Docker-suite synthetic drill for UF_user_flow_5xx and UF_app_5xx_any against real VL."""
    from conftest import eventually

    group = _vl_groups()["obs-uf-user-flows"]
    uf_expr = "_time:5m " + " ".join(
        line.strip() for line in _rule_by_name(group, "UF_user_flow_5xx")["expr"].splitlines()
    )
    app_expr = "_time:5m " + " ".join(
        line.strip() for line in _rule_by_name(group, "UF_app_5xx_any")["expr"].splitlines()
    )

    def _log(path, request_host):
        return {
            "_msg": "traefik_access",
            "host": "sibling-host",
            "container_name": "coolify-proxy",
            "request_host": request_host,
            "request_path": path,
            "status": 500,
            "client_host": "203.0.113.9",
            "drill": "true",
        }

    # 3 synthetic drill=true 500s on registration finish (with dummy token
    # that must never surface in grouped output) plus 7 other 500s on
    # arbitrary critical paths (total 10 for UF_app_5xx_any).
    _inject_vl(
        [_log("/courses/register/finish/DRILL_SECRET_TOKEN/", "datatalks.club") for _ in range(3)]
        + [_log(f"/events/e{n}/reg/register", "datatalks.club") for n in range(7)]
    )

    def _flows():
        rows = [r for r in _query_vl(uf_expr) if r.get("host") == "sibling-host"]
        by_flow = {r["flow"]: r for r in rows}
        if "courses_register_finish" in by_flow and "event_register" in by_flow:
            return by_flow
        return None

    by_flow = eventually(_flows, timeout=20)
    assert by_flow["courses_register_finish"]["app"] == "website"
    assert int(by_flow["courses_register_finish"]["err_count"]) >= 3
    assert "DRILL_SECRET_TOKEN" not in json.dumps(_query_vl(uf_expr))

    def _app_rows():
        rows = [r for r in _query_vl(app_expr) if r.get("host") == "sibling-host"]
        if rows and int(rows[0]["err_count"]) >= 10:
            return rows
        return None

    app_rows = eventually(_app_rows, timeout=20)
    assert app_rows[0]["drill"] == "true"


def test_docker_drill_vm_f4_no_healthy_backend(drill_stack):
    """Docker-suite synthetic drill for F4_no_healthy_backend against real VM."""
    from conftest import eventually, execute

    expr = _rule_by_name(_vm_groups()["obs-f4-infra-health"], "F4_no_healthy_backend")["expr"]

    def _push_vm(lines_text):
        execute(
            "drill-alerter",
            "import urllib.request; "
            f"req = urllib.request.Request('http://victoria-metrics:8428/api/v1/import/prometheus', "
            f"data={lines_text!r}.encode()); "
            "urllib.request.urlopen(req, timeout=5).read()",
        )

    def _query_vm():
        raw = execute(
            "drill-alerter",
            "import urllib.request, urllib.parse; "
            f"data = urllib.parse.urlencode({{'query': {expr!r}}}).encode(); "
            "print(urllib.request.urlopen('http://victoria-metrics:8428/api/v1/query', data=data, timeout=5).read().decode())",
        )
        return json.loads(raw)["data"]["result"]

    now_ms = int(time.time() * 1000)
    # a3464663: the zero-healthy leg requires a live cadvisor scrape, so the
    # drill must provide up{job="cadvisor"} for the synthetic host.
    _push_vm(
        f'up{{job="cadvisor",host="drill-host"}} 1 {now_ms - 120000}\n'
        f'up{{job="cadvisor",host="drill-host"}} 1 {now_ms - 45000}\n'
        f'up{{job="cadvisor",host="drill-host"}} 1 {now_ms}\n'
    )
    # Push increasing drill traffic with zero healthy drill containers -> must fire.
    # Include timestamps outside VM's default 30s search.latencyOffset so increase()
    # sees >=2 samples immediately.
    _push_vm(
        f'traefik_router_requests_total{{host="drill-host",router="origin-website-drill@file",'
        f'service="http-0-nax9-drill@docker",code="200",drill="true"}} 10 {now_ms - 120000}\n'
        f'traefik_router_requests_total{{host="drill-host",router="origin-website-drill@file",'
        f'service="http-0-nax9-drill@docker",code="200",drill="true"}} 25 {now_ms - 45000}\n'
        f'traefik_router_requests_total{{host="drill-host",router="origin-website-drill@file",'
        f'service="http-0-nax9-drill@docker",code="200",drill="true"}} 35 {now_ms}\n'
    )
    firing = eventually(lambda: [r for r in _query_vm() if r["metric"].get("drill") == "true"] or None, timeout=20)
    assert firing[0]["metric"] == {"host": "drill-host", "drill": "true"}

    # Push a healthy drill container -> must clear immediately.
    now_ms = int(time.time() * 1000)
    _push_vm(
        f'container_health_state{{host="drill-host",name="nax9-drill",drill="true"}} 1 {now_ms - 45000}\n'
        f'container_health_state{{host="drill-host",name="nax9-drill",drill="true"}} 1 {now_ms}\n'
    )
    eventually(lambda: [r for r in _query_vm() if r["metric"].get("drill") == "true"] == [], timeout=20)


def test_docker_replay_f4_obs_restart_20261212(drill_stack):
    """Replay of the 2026-12-12 20:09-20:18Z false page (a3464663).

    Incident shape: recent website traffic, container_health_state
    absent/stale (obs-cadvisor restarting, up flapping 0), Traefik still
    serving (traefik_service_server_up == 1). The zero-healthy leg must NOT
    fire. Flip to a real outage (cadvisor up, Traefik pool gone, still zero
    healthy) and it must fire.
    """
    from conftest import eventually, execute

    expr = _rule_by_name(_vm_groups()["obs-f4-infra-health"], "F4_no_healthy_backend")["expr"]

    def _push_vm(lines_text):
        execute(
            "drill-alerter",
            "import urllib.request; "
            f"req = urllib.request.Request('http://victoria-metrics:8428/api/v1/import/prometheus', "
            f"data={lines_text!r}.encode()); "
            "urllib.request.urlopen(req, timeout=5).read()",
        )

    def _query_vm():
        raw = execute(
            "drill-alerter",
            "import urllib.request, urllib.parse; "
            f"data = urllib.parse.urlencode({{'query': {expr!r}}}).encode(); "
            "print(urllib.request.urlopen('http://victoria-metrics:8428/api/v1/query', data=data, timeout=5).read().decode())",
        )
        return json.loads(raw)["data"]["result"]

    def _query_raw(query):
        raw = execute(
            "drill-alerter",
            "import urllib.request, urllib.parse; "
            f"data = urllib.parse.urlencode({{'query': {query!r}}}).encode(); "
            "print(urllib.request.urlopen('http://victoria-metrics:8428/api/v1/query', data=data, timeout=5).read().decode())",
        )
        return json.loads(raw)["data"]["result"]

    def _firing_rows():
        return [r for r in _query_vm() if r["metric"].get("host") == "replay-host"]

    now_ms = int(time.time() * 1000)
    # Phase 1 (20:09-20:18Z shape): traffic present, health absent, cadvisor
    # down, Traefik still serving -> must stay silent.
    _push_vm(
        f'traefik_router_requests_total{{host="replay-host",router="origin-website-replay@file",'
        f'service="http-0-nax9-replay@docker",code="200"}} 100 {now_ms - 600000}\n'
        f'traefik_router_requests_total{{host="replay-host",router="origin-website-replay@file",'
        f'service="http-0-nax9-replay@docker",code="200"}} 200 {now_ms - 300000}\n'
        f'traefik_router_requests_total{{host="replay-host",router="origin-website-replay@file",'
        f'service="http-0-nax9-replay@docker",code="200"}} 300 {now_ms}\n'
        f'up{{job="cadvisor",host="replay-host"}} 0 {now_ms - 300000}\n'
        f'up{{job="cadvisor",host="replay-host"}} 0 {now_ms}\n'
        f'traefik_service_server_up{{host="replay-host",service="http-0-nax9-replay@docker"}} 1 {now_ms - 300000}\n'
        f'traefik_service_server_up{{host="replay-host",service="http-0-nax9-replay@docker"}} 1 {now_ms}\n'
    )
    # No healthy-container series pushed at all (absent, as during the restart).
    # First prove the preconditions are visible so the silence below is real,
    # not a vacuous pass on un-ingested samples.
    traffic_query = (
        'sum by (host) '
        '(increase(traefik_router_requests_total{host="replay-host"}[15m])) > 0'
    )
    eventually(lambda: _query_raw(traffic_query) or None, timeout=20)
    time.sleep(2)
    assert _firing_rows() == [], f"false page on obs-restart shape: {_firing_rows()}"

    # Phase 2 (real outage): cadvisor recovers and still reports zero healthy,
    # Traefik pool gone (veto series at 0) -> must fire.
    now_ms = int(time.time() * 1000)
    _push_vm(
        f'up{{job="cadvisor",host="replay-host"}} 1 {now_ms - 45000}\n'
        f'up{{job="cadvisor",host="replay-host"}} 1 {now_ms}\n'
        f'traefik_service_server_up{{host="replay-host",service="http-0-nax9-replay@docker"}} 0 {now_ms - 45000}\n'
        f'traefik_service_server_up{{host="replay-host",service="http-0-nax9-replay@docker"}} 0 {now_ms}\n'
        f'traefik_router_requests_total{{host="replay-host",router="origin-website-replay@file",'
        f'service="http-0-nax9-replay@docker",code="200"}} 400 {now_ms - 45000}\n'
        f'traefik_router_requests_total{{host="replay-host",router="origin-website-replay@file",'
        f'service="http-0-nax9-replay@docker",code="200"}} 450 {now_ms}\n'
    )
    firing = eventually(_firing_rows, timeout=20)
    assert firing[0]["metric"]["host"] == "replay-host"


CADVISOR_COMPOSE = ROOT / "docker-compose.cadvisor.yml"


@pytest.mark.no_drill_stack
def test_cadvisor_signal_degraded_silences_f4_zero_healthy():
    # a3464663: on 2026-12-12 up{job="cadvisor"} stayed 1 while scrapes took
    # 6-25s and named health series vanished, so up-only guards were not
    # enough. A non-paging degraded signal must veto/inhibit the F4
    # zero-healthy legs during every cadvisor restart or slow scrape.
    group = _vm_groups()["obs-a5-container"]
    rule = _rule_by_name(group, "A5_cadvisor_signal_degraded")
    expr = rule["expr"]
    assert 'up{job="cadvisor"} == 0' in expr
    assert 'scrape_duration_seconds{job="cadvisor"} > 3' in expr
    assert 'process_start_time_seconds{job="cadvisor"}) < 600' in expr
    assert "for" not in rule
    assert rule["keep_firing_for"] == "10m"
    assert rule["labels"]["severity"] == "info"

    f4 = _rule_by_name(_vm_groups()["obs-f4-infra-health"], "F4_no_healthy_backend")["expr"]
    assert 'scrape_duration_seconds{job="cadvisor"} > 3' in f4
    assert 'process_start_time_seconds{job="cadvisor"}) < 600' in f4

    config = yaml.safe_load(ALERTMANAGER.read_text())
    route = next(
        r for r in config["route"]["routes"]
        if r.get("matchers") == ['alertname="A5_cadvisor_signal_degraded"']
    )
    assert route["receiver"] == "obs-log"
    inhibit = next(
        r for r in config["inhibit_rules"]
        if r.get("source_matchers") == ['alertname="A5_cadvisor_signal_degraded"']
    )
    target = " ".join(inhibit["target_matchers"])
    assert "F4_no_healthy_backend" in target
    assert "F4_prod_service_no_healthy_backend" in target
    assert inhibit["equal"] == ["host"]
    assert "5xx" not in target and "catchall" not in target.lower()


@pytest.mark.no_drill_stack
def test_cadvisor_keeps_container_labels_off():
    # a3464663 root cause: --store_container_labels=true blew the cAdvisor
    # exposition up to ~62MB (6-25s scrapes) and VM dropped the `name` label,
    # erasing container_health_state for every app. Keep it off.
    command = yaml.safe_load(CADVISOR_COMPOSE.read_text())["services"]["cadvisor"]["command"]
    assert "--store_container_labels=false" in command
    assert "--store_container_labels=true" not in command


def test_docker_replay_cadvisor_degraded_20261212(drill_stack):
    """Replay of the real 2026-12-12 signal shape on contabo-a (a3464663).

    Live VM at 20:10Z: up{job="cadvisor"}=1, scrape_duration 8.8s, cadvisor
    process 53s old, no named container_health_state, and (slack-mod-app
    case) no traefik_service_server_up series to veto on. F4 must stay silent
    and A5_cadvisor_signal_degraded must fire for the host (inhibit source).
    20:15Z shape (25s scrape, older process) is degraded too. With a healthy
    cadvisor (fast scrape, old process) the same zero-healthy + traffic state
    is a real outage and F4 must fire. One host per scenario: VM hides samples
    newer than its 30s latency offset, so states are not flipped in place.
    """
    from conftest import eventually, execute

    groups = _vm_groups()
    f4_expr = _rule_by_name(groups["obs-f4-infra-health"], "F4_no_healthy_backend")["expr"]
    degraded_expr = _rule_by_name(groups["obs-a5-container"], "A5_cadvisor_signal_degraded")["expr"]

    def _push_vm(lines_text):
        execute(
            "drill-alerter",
            "import urllib.request; "
            f"req = urllib.request.Request('http://victoria-metrics:8428/api/v1/import/prometheus', "
            f"data={lines_text!r}.encode()); "
            "urllib.request.urlopen(req, timeout=5).read()",
        )

    def _query(query, host):
        raw = execute(
            "drill-alerter",
            "import urllib.request, urllib.parse; "
            f"data = urllib.parse.urlencode({{'query': {query!r}}}).encode(); "
            "print(urllib.request.urlopen('http://victoria-metrics:8428/api/v1/query', data=data, timeout=5).read().decode())",
        )
        return [r for r in json.loads(raw)["data"]["result"] if r["metric"].get("host") == host]

    def _seed(host, scrape_s, process_age_s):
        now_ms = int(time.time() * 1000)
        svc = f'host="{host}",router="origin-website-replay@file",service="http-0-nax9-{host}@docker",code="200"'
        lines = [
            f"traefik_router_requests_total{{{svc}}} 100 {now_ms - 600000}",
            f"traefik_router_requests_total{{{svc}}} 200 {now_ms - 300000}",
            f"traefik_router_requests_total{{{svc}}} 300 {now_ms - 45000}",
        ]
        for ts in (now_ms - 60000, now_ms - 45000):
            start = ts / 1000 - process_age_s
            lines += [
                f'up{{job="cadvisor",host="{host}"}} 1 {ts}',
                f'scrape_duration_seconds{{job="cadvisor",host="{host}"}} {scrape_s} {ts}',
                f'process_start_time_seconds{{job="cadvisor",host="{host}"}} {start:.3f} {ts}',
            ]
        # No container_health_state and no traefik_service_server_up at all.
        _push_vm("\n".join(lines) + "\n")
        traffic = f'sum by (host) (increase(traefik_router_requests_total{{host="{host}"}}[15m])) > 0'
        eventually(lambda: _query(traffic, host), timeout=20)

    # 20:10Z restart shape: up=1, 8.8s scrape, process 53s old -> silent.
    _seed("replay-restart-host", 8.82, 53)
    eventually(lambda: _query(degraded_expr, "replay-restart-host"), timeout=20)
    assert _query(f4_expr, "replay-restart-host") == []

    # 20:15Z slow-scrape shape: 25s scrape, process 6m old -> still silent.
    _seed("replay-slow-host", 25.1, 360)
    eventually(lambda: _query(degraded_expr, "replay-slow-host"), timeout=20)
    assert _query(f4_expr, "replay-slow-host") == []

    # Healthy cadvisor (0.15s scrape, 4.6 days old), zero healthy containers,
    # no Traefik pool -> real outage still fires, degraded signal absent.
    _seed("replay-outage-host", 0.15, 400000)
    firing = eventually(lambda: _query(f4_expr, "replay-outage-host"), timeout=20)
    assert firing[0]["metric"]["host"] == "replay-outage-host"
    assert _query(degraded_expr, "replay-outage-host") == []


def test_app_5xx_covers_agent_hub():
    text = (Path(__file__).resolve().parents[1] / "configs/vmalert/rules-vl.yml").read_text()
    flow, app = text.split("- alert: UF_app_5xx_any")
    app = app.split("\n- name:")[0]
    assert r"|^hub\\.dtcdev\\.click$" in app
    assert r'replace_regexp ("^hub\\.dtcdev\\.click$", "hub") at app' in app
    assert "hub\\\\.dtcdev" not in flow.split("- alert: UF_user_flow_5xx")[1]
