"""f5d8e22b latency: rules + scrape + drill-alerter unit (no docker)."""
from __future__ import annotations

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def test_rules_have_slowness():
    text = (ROOT / "alerts" / "rules.yaml").read_text()
    assert "A10_service_p95_slow" in text
    assert "A11_probe_ttfb_slow" in text
    assert "for: 10m" in text
    assert "dev@dtcdev.click" in text
    assert "alerts@dtcdev.click" in text
    assert "> 2.5" in text
    assert "> 3" in text


def test_native_vmalert_has_a10():
    text = (ROOT / "configs" / "vmalert" / "rules-vm.yml").read_text()
    assert "obs-a10-slowness" in text
    assert "A10_service_p95_slow" in text
    assert "traefik_service_request_duration_seconds_bucket" in text
    assert "> 2.5" in text
    assert "for: 10m" in text
    assert "class: A10" in text


def test_a10_dev_split_and_traffic_floor():
    """t181f4832: dev services downgraded to warning, both rules need a
    real-traffic floor so a handful of slow requests cannot page."""
    import yaml

    raw = (ROOT / "configs" / "vmalert" / "rules-vm.yml").read_text()
    assert ">= 0.05" in raw
    assert "traefik_service_requests_total" in raw
    assert "A10_dev_service_p95_slow" in raw

    rules = yaml.safe_load(raw)
    group = next(g for g in rules["groups"] if g["name"] == "obs-a10-slowness")
    by_name = {r["alert"]: r for r in group["rules"]}
    assert set(by_name) == {"A10_service_p95_slow", "A10_dev_service_p95_slow"}
    crit, dev = by_name["A10_service_p95_slow"], by_name["A10_dev_service_p95_slow"]
    assert crit["labels"] == {"severity": "critical", "class": "A10"}
    assert dev["labels"] == {"severity": "warning", "class": "A10"}
    assert crit["for"] == dev["for"] == "10m"
    dev_services = '.*(dev|wodajblzizrjunwme3ossav3).*'
    decl = yaml.safe_load((ROOT / "alerts" / "rules.yaml").read_text())
    decl_by_name = {r["id"]: r for r in decl["rules"]}
    for rule, operator in ((crit, "!~"), (dev, "=~")):
        selector = f'service{operator}"{dev_services}"'
        # Native vmalert also uses the selector in the hysteresis branch:
        # fire p95 + fire rate + hysteresis p95 + hysteresis rate.
        # 9d5b3978: the hysteresis branch must carry the same traffic floor
        # as the fire leg, or a fired alert stays firing on trickle traffic.
        assert rule["expr"].count(selector) == 4
        assert rule["expr"].count(">= 0.05") == 2
        hysteresis = rule["expr"].split("or on (service)", 1)[1]
        assert ">= 0.05" in hysteresis
        assert decl_by_name[rule["alert"]]["expr"].count(selector) == 2


def test_a10_semantic_unittest_fixture():
    """vmalert-tool unittest: run with
    `vmalert-tool unittest --files tests/fixtures/a10-unittest.yml`
    (engine version matches prod vmalert v1.115.0)."""
    fix = ROOT / "tests" / "fixtures" / "a10-unittest.yml"
    assert fix.exists()
    ftext = fix.read_text()
    assert "../../configs/vmalert/rules-vm.yml" in ftext
    # every scenario the rule split must distinguish
    for service in (
        "web-prod@docker",      # slow + busy -> critical fires
        "web-sandbox@docker",   # slow + trickle -> floor blocks
        "aisl-dev-source-web@file",  # slow + busy -> warning; + trickle -> quiet
        "http-0-wodajblzizrjunwme3ossav3-web-2567@docker",  # staging -> warning
        "web-fast@docker",      # fast + busy -> quiet
        "web-hyst@docker",      # slow -> fires -> band (2.0,2.5] stays firing -> fast resolves
        "web-hyst-floor@docker",  # slow -> fires -> trickle slow resolves (9d5b3978)
    ):
        assert service in ftext
    assert "groupname: obs-a10-slowness" in ftext


def test_prometheus_has_traefik_wg():
    text = (ROOT / "configs" / "vm" / "prometheus.yml").read_text()
    assert "job_name: traefik" in text
    assert "10.100.0.1:8082" in text
    assert "10.100.0.2:8082" in text
    lat = (ROOT / "configs" / "vm" / "prometheus.latency.yml").read_text()
    assert "10.100.0.1:8082" in lat


def test_latency_compose_30d_cap():
    for name in ("docker-compose.prod.yml", "docker-compose.yml"):
        text = (ROOT / name).read_text()
        assert "victoria-metrics-latency" in text
        assert "-retentionPeriod=30d" in text
        assert "mem_limit: 256m" in text
        assert ":8429" in text


def test_drill_alerter_latency_path():
    text = (ROOT / "scripts" / "drill_alerter.py").read_text()
    assert "LATENCY_URL" in text
    assert "LATENCY_WARN_SEC" in text
    assert "latency" in text


def test_alb_export_script_readonly():
    text = (ROOT / "scripts" / "latency-alb-export.sh").read_text()
    assert "get-metric-statistics" in text
    assert "TargetResponseTime" in text
    assert "s3 cp" in text
    # no other AWS writes
    assert "put-bucket" not in text
    assert "delete-" not in text
    assert re.search(r"coolify/obs/latency/alb", text)

def test_a10_ac3_dev_only_route_and_hysteresis():
    """f5d8e22b AC3: slowness mail goes ONLY to dev@dtcdev.click from
    the global alerts@dtcdev.click SES sender, and the native
    p95 rules hold a recovery hysteresis band at 2.0s."""
    tmpl = (ROOT / "configs" / "alertmanager" / "alertmanager.yml.template").read_text()
    import yaml

    cfg = yaml.safe_load(tmpl)
    routes = cfg["route"]["routes"]
    a10_routes = [r for r in routes if 'class="A10"' in str(r.get("matchers", []))]
    assert len(a10_routes) == 1, routes
    # first match wins: drills keep precedence over the A10 route
    drill_idx = min(i for i, r in enumerate(routes) if "drill" in str(r.get("matchers", [])))
    assert routes.index(a10_routes[0]) > drill_idx
    # the old alertname route for the dev rule is covered by the class route
    assert not [r for r in routes if 'A10_dev_service_p95_slow' in str(r.get("matchers", []))]

    recv = {r["name"]: r for r in cfg["receivers"]}
    slow = recv["slowness-dev"]
    emails = slow["email_configs"]
    assert len(emails) == 1
    assert emails[0]["to"] == "dev@dtcdev.click"
    assert emails[0]["send_resolved"] is True
    for receiver in recv.values():
        for email in receiver.get("email_configs", []):
            assert not {"from", "smarthost", "auth_username", "auth_password"} & email.keys()
    # prod-real must never receive slowness: class A10 route -> slowness-dev only
    prod_tos = [e["to"] for e in recv["prod-real"]["email_configs"]]
    assert prod_tos == ["dev@dtcdev.click"]
    assert cfg["global"]["smtp_from"] == "alerts@dtcdev.click"
    assert cfg["global"]["smtp_smarthost"] == "__SMTP_SMARTHOST__"
    assert cfg["global"]["smtp_auth_username"] == "__SMTP_USER__"
    assert cfg["global"]["smtp_auth_password"] == "__SMTP_PASSWORD__"
    # remaining warnings stay dev-only (t1885u), below the A10 route so the dev
    # p95 warning keeps its alerts@ sender
    warn_routes = [r for r in routes if 'severity="warning"' in str(r.get("matchers", []))]
    assert len(warn_routes) == 1 and warn_routes[0]["receiver"] == "dev-only"
    assert routes.index(a10_routes[0]) < routes.index(warn_routes[0])
    assert all(e["to"] == "dev@dtcdev.click" for r in recv.values() for e in r.get("email_configs", []))

    raw = (ROOT / "configs" / "vmalert" / "rules-vm.yml").read_text()
    rules = yaml.safe_load(raw)
    group = next(g for g in rules["groups"] if g["name"] == "obs-a10-slowness")
    by_name = {r["alert"]: r for r in group["rules"]}
    for name in ("A10_service_p95_slow", "A10_dev_service_p95_slow"):
        expr = by_name[name]["expr"]
        assert f'ALERTS{{alertname="{name}", alertstate="firing"}}' in expr
        assert "> 2.0" in expr  # recovery threshold below the 2.5 fire threshold
        assert "max by (service)" in expr  # keeps the alert label set stable

    installer = (ROOT / "scripts" / "install-obs-alerting.sh").read_text()
    for ph in ("__SMTP_SMARTHOST__", "__SMTP_USER__", "__SMTP_PASSWORD__"):
        assert ph in installer
    assert "resolve(\"alerts\")" in installer
