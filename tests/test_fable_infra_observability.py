"""Fable infra audit: retention, scrape targets, cardinality and alert coverage."""
from __future__ import annotations

from pathlib import Path

import yaml
import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.no_drill_stack


def _alerts():
    rules = yaml.safe_load((ROOT / "configs/vmalert/rules-vm.yml").read_text())
    return {
        rule["alert"]: rule
        for group in rules["groups"]
        for rule in group.get("rules", [])
        if "alert" in rule
    }


def test_metrics_stores_have_audited_retention_and_memory_caps():
    for filename in ("docker-compose.yml", "docker-compose.prod.yml"):
        services = yaml.safe_load((ROOT / filename).read_text())["services"]
        vm = services["victoria-metrics"]
        vl = services["victoria-logs"]
        assert "-retentionPeriod=30d" in vm["command"]
        assert "-memory.allowedBytes=1073741824" in vm["command"]
        assert vm["mem_limit"] == vm["memswap_limit"] == "2g"
        assert "-retentionPeriod=14d" in vl["command"]
        assert "-memory.allowedBytes=536870912" in vl["command"]
        assert vl["mem_limit"] == vl["memswap_limit"] == "1g"


def test_cadvisor_scrapes_both_hosts_and_bounds_deploy_cardinality():
    config = yaml.safe_load((ROOT / "configs/vm/prometheus.yml").read_text())
    cadvisor = next(job for job in config["scrape_configs"] if job["job_name"] == "cadvisor")
    assert cadvisor["scrape_interval"] == "30s"
    assert cadvisor["scrape_timeout"] == "25s"
    hosts = {
        static["labels"]["host"]
        for static in cadvisor["static_configs"]
        if any(target.endswith(":9101") for target in static["targets"])
    }
    assert hosts == {"contabo-a", "contabo-b"}
    relabels = cadvisor["metric_relabel_configs"]
    normalize_name = next(rule for rule in relabels if rule.get("target_label") == "name")
    assert normalize_name["regex"] == "(.+)-[0-9]{8}T[0-9]{6}"
    assert normalize_name["replacement"] == "$1"
    assert any(rule.get("action") == "labeldrop" and rule.get("regex") == "id" for rule in relabels)


def test_vector_proxy_access_logs_are_allowlisted_on_both_hosts():
    expected_fields = {
        "client_host",
        "request_host",
        "request_path",
        "status",
        "duration_ns",
        "user_agent",
    }
    for host in ("a", "b"):
        config = yaml.safe_load((ROOT / f"configs/vector/contabo-{host}/vector.yaml").read_text())
        transforms = config["transforms"]
        route = transforms["proxy_log_route"]
        assert route["route"]["proxy"] == '.container_name == "coolify-proxy" || .container_name == "/coolify-proxy"'
        assert route["route"]["other"] == '.container_name != "coolify-proxy" && .container_name != "/coolify-proxy"'

        access = transforms["proxy_access_remap"]
        assert access["inputs"] == ["proxy_log_route.proxy"]
        assert access["drop_on_error"] is True
        assert access["drop_on_abort"] is True
        for field in expected_fields:
            assert f'"{field}"' in access["source"]
        assert 'split(string!(access.RequestPath), "?", limit: 2)' in access["source"]
        assert 'get!(value: access, path: ["request_User-Agent"])' in access["source"]
        assert "parse_json(" in access["source"]
        assert "encode_json" not in access["source"]
        assert transforms["logs_remap"]["inputs"] == ["proxy_log_route.other"]

        vl_sink = config["sinks"]["vl_logs"]
        assert set(vl_sink["inputs"]) == {"logs_remap", "proxy_access_remap"}

    vector_tests = yaml.safe_load((ROOT / "tests/vector-fable-accesslog.yaml").read_text())
    assert {test["name"] for test in vector_tests["tests"]} == {
        "proxy access log is reduced to the allowlist",
        "malformed proxy log is dropped",
        "non-proxy container logs continue through the normal remap",
    }


def test_blackbox_covers_aishl_and_website_production_every_15_seconds():
    config = yaml.safe_load((ROOT / "configs/vm/prometheus.yml").read_text())
    jobs = {job["job_name"]: job for job in config["scrape_configs"]}
    job = jobs["blackbox-https"]
    targets = {
        target
        for static in job["static_configs"]
        for target in static["targets"]
    }
    auth_targets = {
        target
        for static in jobs["blackbox-https-auth"]["static_configs"]
        for target in static["targets"]
    }
    assert job["scrape_interval"] == "15s"
    assert "https://aishippinglabs.com/ping" in targets
    # Retire the course hosts while preserving the apex and active apps.
    assert "https://prod.datatalks.club/" not in targets
    for expected in (
        "https://datatalks.club/",
        "https://relay.datatalks.club/health/",
        "https://ops.dtcdev.click/api/health",
        "https://dapier.dtcdev.click/health",
        "https://hub.dtcdev.click/health",
        "https://certificate.datatalks.club/index.html",
    ):
        assert expected in targets, expected
    assert auth_targets == {"https://mod.dtcdev.click/"}
    assert jobs["blackbox-https-auth"]["params"] == {"module": ["http_2xx_or_auth_redirect"]}


def test_f4_h2_and_h5_alerts_cover_the_verified_gaps():
    alerts = _alerts()
    expected = {
        "F4_all_backends_down",
        "F4_5xx_rate_high",
        "F4_cpu_pressure_high",
        "F4_io_pressure_high",
        "H2_container_memory_high",
        "H2_container_oom_kill",
        "H5_traefik_metrics_down",
        "H5_certificate_expiring_14d",
        "H5_certificate_expiring_7d",
        "H5_container_restart_burst",
        "H5_container_unhealthy",
        "H5_postgres_connections_high",
        "H5_postgres_replication_lag",
    }
    assert expected <= alerts.keys()
    assert alerts["F4_all_backends_down"]["expr"].startswith("max by (host, service) (traefik_service_server_up{service!~")
    assert alerts["F4_all_backends_down"]["expr"].endswith(") == 0")
    assert "9gqubsq4lxubaxm27v1mtq9u" in alerts["F4_all_backends_down"]["expr"]
    assert alerts["F4_all_backends_down"]["for"] == "20s"
    assert "traefik_router_requests_total" in alerts["F4_5xx_rate_high"]["expr"]
    assert "node_pressure_cpu_waiting_seconds_total" in alerts["F4_cpu_pressure_high"]["expr"]
    assert "F4_host_load_high" not in alerts
    io = alerts["F4_io_pressure_high"]
    assert io["for"] == "10m"
    assert "node_pressure_io_stalled_seconds_total" in io["expr"]
    assert "> 0.15" in io["expr"] and "> 0.10" in io["expr"]
    assert 'ALERTS{alertname="F4_io_pressure_high", alertstate="firing"}' in io["expr"]
    assert "node_pressure_cpu" not in io["expr"] and "node_load" not in io["expr"]
    assert "0.85" in alerts["H2_container_memory_high"]["expr"]
    assert "container_oom_events_total" in alerts["H2_container_oom_kill"]["expr"]
    assert "container_health_state" in alerts["H5_container_unhealthy"]["expr"]
    assert alerts["F4_cpu_pressure_high"]["for"] == "15m"
    assert "> 0.65" in alerts["F4_cpu_pressure_high"]["expr"]
    assert "F4_catchall_503_burst" in alerts
    assert 'router="catchall@file"' in alerts["F4_catchall_503_burst"]["expr"]
    assert "container_start_time_seconds" in alerts["H5_container_restart_burst"]["expr"]
    assert "pg_stat_database_numbackends" in alerts["H5_postgres_connections_high"]["expr"]
    assert "pg_settings_max_connections" in alerts["H5_postgres_connections_high"]["expr"]
    assert "pg_replication_lag_seconds" in alerts["H5_postgres_replication_lag"]["expr"]

    alertmanager = yaml.safe_load((ROOT / "configs/alertmanager/alertmanager.yml.template").read_text())
    assert alertmanager["route"]["receiver"] == "prod-real"
    prod_real = next(receiver for receiver in alertmanager["receivers"] if receiver["name"] == "prod-real")
    assert "dev@dtcdev.click" in {email["to"] for email in prod_real["email_configs"]}
    assert alerts["F4_all_backends_down"]["labels"]["severity"] == "critical"
    assert alerts["H2_container_oom_kill"]["labels"]["severity"] == "critical"


def test_retention_docs_match_compose_policy():
    readme = (ROOT / "README.md").read_text()
    policy = (ROOT / "docs/retention-s3.md").read_text()
    assert "VM **`-retentionPeriod=30d`**" in readme
    assert "**`-retentionPeriod=30d`**" in policy
