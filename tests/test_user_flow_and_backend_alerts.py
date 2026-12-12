"""UF user-flow 5xx (VL) + F4_no_healthy_backend (VM) rule checks and Docker drills."""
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
    assert uf["labels"] == {"severity": "critical", "class": "UF"}
    expr = uf["expr"]
    for needle in (
        "nax9srpks6z7w1jgpebiuwuo",
        "d18vjytnnuq6xyzi71ulnnhk",
        "/courses/register/",
        "/accounts/signup",
        "/accounts/login",
        "/accounts/google/",
        "/academy/",
        "/events/",
        "stats by (host, flow, drill)",
        "err_count:>=3",
    ):
        assert needle in expr, f"UF_user_flow_5xx expr missing {needle!r}"

    # Annotations must include flow and count only (never raw path/token/email/query).
    summary = uf["annotations"]["summary"]
    description = uf["annotations"]["description"]
    assert "{{ $labels.flow }}" in summary
    assert "{{ $value }}" in summary
    for forbidden in ("$labels.raw_path", "$labels.path", "$labels._msg", "token="):
        assert forbidden not in summary and forbidden not in description

    site = _rule_by_name(group, "UF_site_5xx_any")
    assert site["labels"] == {"severity": "critical", "class": "UF"}
    assert "stats by (host, drill)" in site["expr"]
    assert "err_count:>=10" in site["expr"]


@pytest.mark.no_drill_stack
def test_vm_f4_no_healthy_backend_and_blind_spot_comment():
    raw_vm = RULES_VM.read_text()
    assert "F4_all_backends_down" in raw_vm
    assert "blind spot" in raw_vm.lower()
    assert "traefik_service_server_up" in raw_vm

    group = _vm_groups()["obs-f4-infra-health"]
    assert group["interval"] == "30s"

    # Keep F4_all_backends_down intact while adding F4_no_healthy_backend.
    existing = _rule_by_name(group, "F4_all_backends_down")
    assert existing["expr"] == "max by (host, service) (traefik_service_server_up) == 0"

    rule = _rule_by_name(group, "F4_no_healthy_backend")
    assert rule["for"] == "3m"
    assert rule["labels"] == {"severity": "critical", "class": "F4"}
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


def test_docker_drill_vl_user_flow_and_site_5xx(drill_stack):
    """Docker-suite synthetic drill for UF_user_flow_5xx and UF_site_5xx_any against real VL."""
    from conftest import eventually, execute

    vl_group = _vl_groups()["obs-uf-user-flows"]
    uf_expr = "_time:5m " + " ".join(
        line.strip() for line in _rule_by_name(vl_group, "UF_user_flow_5xx")["expr"].splitlines()
    )
    site_expr = "_time:5m " + " ".join(
        line.strip() for line in _rule_by_name(vl_group, "UF_site_5xx_any")["expr"].splitlines()
    )

    # Inject 3 synthetic drill=true 500 lines on registration finish (with dummy token)
    # plus 7 other 500 lines on arbitrary paths (total 10 for UF_site_5xx_any).
    lines = []
    for i in range(3):
        lines.append(
            json.dumps(
                {
                    "_msg": (
                        f'[07/Dec/2026:12:00:0{i} +0000] '
                        f'"POST /courses/register/finish/DRILL_SECRET_TOKEN_{i}/?email=test@example.com HTTP/1.1" '
                        f'500 145 12345 request_id="drill-{i}" correlation_id="drill-{i}"'
                    ),
                    "host": "drill-host",
                    "container_name": "nax9srpks6z7w1jgpebiuwuo-20261207T000000",
                    "drill": "true",
                }
            )
        )
    for i in range(7):
        lines.append(
            json.dumps(
                {
                    "_msg": (
                        f'[07/Dec/2026:12:00:1{i} +0000] '
                        f'"GET /some-page-{i}/ HTTP/1.1" 500 145 12345 '
                        f'request_id="drill-site-{i}" correlation_id="drill-site-{i}"'
                    ),
                    "host": "drill-host",
                    "container_name": "d18vjytnnuq6xyzi71ulnnhk-20261207T000000",
                    "drill": "true",
                }
            )
        )
    payload = "\n".join(lines) + "\n"

    execute(
        "drill-alerter",
        "import urllib.request; "
        f"req = urllib.request.Request('http://victoria-logs:9428/insert/jsonline', "
        f"data={payload!r}.encode(), headers={{'Content-Type': 'application/stream+json'}}); "
        "urllib.request.urlopen(req, timeout=5).read()",
    )

    def _query_vl(expr):
        out = execute(
            "drill-alerter",
            "import urllib.request, urllib.parse; "
            f"data = urllib.parse.urlencode({{'query': {expr!r}}}).encode(); "
            "print(urllib.request.urlopen('http://victoria-logs:9428/select/logsql/query', data=data, timeout=5).read().decode())",
        ).strip()
        return [json.loads(line) for line in out.splitlines() if line.strip()]

    uf_rows = eventually(lambda: _query_vl(uf_expr) or None, timeout=20)
    assert len(uf_rows) == 1
    assert uf_rows[0]["host"] == "drill-host"
    assert uf_rows[0]["flow"] == "courses_register_finish"
    assert uf_rows[0]["drill"] == "true"
    assert int(uf_rows[0]["err_count"]) >= 3
    assert "DRILL_SECRET_TOKEN" not in json.dumps(uf_rows)
    assert "test@example.com" not in json.dumps(uf_rows)

    site_rows = eventually(lambda: _query_vl(site_expr) or None, timeout=20)
    assert len(site_rows) == 1
    assert site_rows[0]["host"] == "drill-host"
    assert site_rows[0]["drill"] == "true"
    assert int(site_rows[0]["err_count"]) >= 10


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
