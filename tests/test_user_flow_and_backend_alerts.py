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
    assert rule["for"] == "1m"
    assert rule["labels"] == {"severity": "critical", "class": "F4"}
    expr = rule["expr"]
    assert "traefik_router_requests_total" in expr
    assert "container_health_state" in expr
    assert "nax9" in expr and "d18v" in expr
    assert "drill" in expr
    assert "> 0.5" in expr


@pytest.mark.no_drill_stack
def test_uf_and_f4_routing_dev_only():
    config = yaml.safe_load(ALERTMANAGER.read_text())
    receivers = {r["name"]: r for r in config["receivers"]}
    for name in ("prod-real", "dev-only"):
        tos = [e["to"] for e in receivers[name]["email_configs"]]
        assert tos == ["dev@dtcdev.click"], f"{name} must send only to dev@dtcdev.click"
    drill_route = next(r for r in config["route"]["routes"] if 'drill="true"' in r["matchers"])
    assert drill_route["receiver"] == "dev-only"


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
