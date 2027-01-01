"""A7_log_error_burst (VL) noise exclusions + contabo-ci-2 Vector exclusion.

Regression coverage for:
- 2026-12-30T06:25:55Z false A7_log_error_burst alert on contabo-ci-2, where
  ephemeral `t5-staging-pg` (postgres:16) rehearsal containers emitted >1,000
  expected negative-test Postgres `ERROR:` lines per 2m window.
- 2027-01-01T10:37:55Z false A7_log_error_burst alert on contabo-c, where an
  external anonymous scanner probing bogus `/images/...` and `/blog/...` paths
  caused rolling website containers (`nax9srpks6z7w1jgpebiuwuo-*` and
  `d18vjytnnuq6xyzi71ulnnhk-*`) to emit >500 `course_management.observability.events`
  `ERROR` lines per minute with `"message":"observability exception reported type=Http404"`
  while all public endpoints and real user requests returned 200 OK.
"""
from __future__ import annotations

import json
from pathlib import Path
import time

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
RULES_VL = ROOT / "configs" / "vmalert" / "rules-vl.yml"
VECTOR_CI2 = ROOT / "configs" / "vector" / "contabo-ci-2" / "vector.yaml"
VECTOR_CI2_TESTS = ROOT / "tests" / "vector-contabo-ci-2.yaml"


def _a7_group() -> dict:
    data = yaml.safe_load(RULES_VL.read_text())
    return next(g for g in data["groups"] if g["name"] == "obs-a7-log-pipeline")


def _a7_rule(alert_name: str) -> dict:
    group = _a7_group()
    return next(r for r in group["rules"] if r.get("alert") == alert_name)


@pytest.mark.no_drill_stack
def test_a7_log_error_burst_excludes_ephemeral_rehearsal_and_http404_scanner_noise():
    group = _a7_group()
    assert group["type"] == "vlogs"
    assert group["interval"] == "2m"

    gap = _a7_rule("A7_log_pipeline_gap")
    assert gap["expr"] == "* | stats by (host) count() as log_count | filter log_count:<10"
    assert gap["for"] == "2m"

    burst = _a7_rule("A7_log_error_burst")
    assert burst["for"] == "2m"
    assert burst["labels"] == {"severity": "warning", "class": "A7"}
    expr = burst["expr"]
    assert "* ERROR" in expr
    assert '!"observability exception reported type=Http404"' in expr
    assert 'container_name:!~"^/?(backup-restore-test|t[0-9]+-.*|dapier-address-[0-9a-f]+)$"' in expr
    assert "stats by (host) count() as err_count" in expr
    assert "filter err_count:>50" in expr


@pytest.mark.no_drill_stack
def test_vector_contabo_ci_2_excludes_ephemeral_containers_and_allowlists_proxy():
    config = yaml.safe_load(VECTOR_CI2.read_text())
    excludes = set(config["sources"]["docker_logs"]["exclude_containers"])
    for prefix in (
        "vector-contabo-ci-2",
        "victoria-metrics",
        "victoria-logs",
        "backup-restore-test",
        "t4-",
        "t5-",
        "dapier-address-",
    ):
        assert prefix in excludes, prefix

    transforms = config["transforms"]
    access = transforms["proxy_access_remap"]
    assert access["drop_on_error"] is True
    assert access["drop_on_abort"] is True
    assert '"host": "contabo-ci-2"' in access["source"]
    assert 'split(string!(access.RequestPath), "?", limit: 2)' in access["source"]

    remap = transforms["logs_remap"]
    assert remap["drop_on_abort"] is True
    assert "backup-restore-test|t[0-9]+-.*|dapier-address-[0-9a-f]+" in remap["source"]
    assert '.host = "contabo-ci-2"' in remap["source"]

    vector_tests = yaml.safe_load(VECTOR_CI2_TESTS.read_text())
    assert len(vector_tests["tests"]) >= 5


def _inject_vl(lines: list[dict]) -> None:
    from conftest import execute

    payload = "\n".join(json.dumps(line) for line in lines) + "\n"
    execute(
        "drill-alerter",
        "import urllib.request; "
        "req = urllib.request.Request('http://victoria-logs:9428/insert/jsonline', "
        f"data={payload!r}.encode(), headers={{'Content-Type': 'application/stream+json'}}); "
        "urllib.request.urlopen(req, timeout=5).read()",
    )


def _query_vl(expr: str) -> list[dict]:
    from conftest import execute

    out = execute(
        "drill-alerter",
        "import urllib.request, urllib.parse; "
        f"data = urllib.parse.urlencode({{'query': {expr!r}}}).encode(); "
        "print(urllib.request.urlopen('http://victoria-logs:9428/select/logsql/query', data=data, timeout=5).read().decode())",
    ).strip()
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def test_docker_replay_a7_contabo_ci_2_rehearsal_burst(drill_stack):
    """Replay the 2026-12-30T06:21-06:23Z contabo-ci-2 t5-staging-pg burst against real VictoriaLogs."""
    from conftest import eventually

    burst_expr = "_time:2m " + _a7_rule("A7_log_error_burst")["expr"]

    # Phase 1: >50 expected negative-test Postgres ERROR lines from ephemeral
    # rehearsal/restore containers + 10 errors from coolify (below 50) -> silent.
    ephemeral_lines = [
        {
            "_msg": "2026-12-30 06:21:24.917 UTC [1177] ERROR:  permission denied for table items",
            "host": "contabo-ci-2-replay",
            "container_name": cname,
        }
        for cname in (
            "t5-staging-pg",
            "/t5-staging-pg",
            "t4-load-pg",
            "backup-restore-test",
            "dapier-address-a7c3a3d9",
        )
        for _ in range(60)
    ] + [
        {
            "_msg": "ERROR: sub-threshold real service log",
            "host": "contabo-ci-2-replay",
            "container_name": "coolify",
        }
        for _ in range(10)
    ]
    _inject_vl(ephemeral_lines)
    # Prove ingestion completed before asserting silence on A7_log_error_burst.
    eventually(
        lambda: _query_vl('_time:2m host:"contabo-ci-2-replay" ERROR | stats count() as c') or None,
        timeout=20,
    )
    time.sleep(1)
    assert [r for r in _query_vl(burst_expr) if r.get("host") == "contabo-ci-2-replay"] == []

    # Phase 2: >50 real service ERROR lines (both named container and missing
    # container_name) must still fire A7_log_error_burst.
    real_lines = [
        {
            "_msg": f"ERROR: real application failure {i}",
            "host": "contabo-ci-2-replay",
            "container_name": "coolify",
        }
        for i in range(45)
    ] + [
        {
            "_msg": f"ERROR: host-level or synthetic canary failure {i}",
            "host": "contabo-ci-2-nocontainer",
        }
        for i in range(55)
    ]
    _inject_vl(real_lines)

    def _both_firing():
        rows = {r.get("host"): int(r["err_count"]) for r in _query_vl(burst_expr)}
        if rows.get("contabo-ci-2-replay", 0) >= 55 and rows.get("contabo-ci-2-nocontainer", 0) >= 55:
            return rows
        return None

    firing = eventually(_both_firing, timeout=20)
    assert firing["contabo-ci-2-replay"] == 55
    assert firing["contabo-ci-2-nocontainer"] == 55


def test_docker_replay_a7_contabo_c_http404_scanner_burst(drill_stack):
    """Replay the 2027-01-01T10:33-10:42Z contabo-c website Http404 scanner burst against VictoriaLogs."""
    from conftest import eventually

    burst_expr = "_time:2m " + _a7_rule("A7_log_error_burst")["expr"]

    # Phase 1: >50 handled Http404 scanner hits across both rolling website
    # containers + 10 real unhandled ValueError lines (below 50) -> silent.
    scanner_lines = [
        {
            "_msg": json.dumps(
                {
                    "timestamp": "2027-01-01T10:34:00.274+00:00",
                    "level": "ERROR",
                    "logger": "course_management.observability.events",
                    "message": "observability exception reported type=Http404",
                    "request_id": f"scanner-{cname}-{i}",
                    "correlation_id": f"scanner-{cname}-{i}",
                    "source": "django.request",
                    "exception_type": "Http404",
                    "traceback": [
                        {"file": "base.py", "line": 198, "function": "_get_response"},
                        {"file": "public_views.py", "line": 3418, "function": "media"},
                    ],
                }
            ),
            "host": "contabo-c-replay",
            "container_name": cname,
        }
        for cname in (
            "nax9srpks6z7w1jgpebiuwuo-20270101T090717",
            "d18vjytnnuq6xyzi71ulnnhk-20270101T090837",
        )
        for i in range(60)
    ] + [
        {
            "_msg": json.dumps(
                {
                    "timestamp": "2027-01-01T10:34:01.000+00:00",
                    "level": "ERROR",
                    "logger": "course_management.observability.events",
                    "message": "observability exception reported type=ValueError",
                    "request_id": f"real-err-{i}",
                    "source": "django.request",
                    "exception_type": "ValueError",
                }
            ),
            "host": "contabo-c-replay",
            "container_name": "d18vjytnnuq6xyzi71ulnnhk-20270101T090837",
        }
        for i in range(10)
    ]
    _inject_vl(scanner_lines)
    eventually(
        lambda: [
            r
            for r in _query_vl('_time:2m host:"contabo-c-replay" ERROR | stats count() as c')
            if int(r["c"]) >= 130
        ]
        or None,
        timeout=20,
    )
    time.sleep(1)
    assert [r for r in _query_vl(burst_expr) if r.get("host") == "contabo-c-replay"] == []

    # Phase 2: >50 real unhandled website exceptions (non-Http404) must still fire A7_log_error_burst.
    real_website_errors = [
        {
            "_msg": json.dumps(
                {
                    "timestamp": "2027-01-01T10:35:00.000+00:00",
                    "level": "ERROR",
                    "logger": "course_management.observability.events",
                    "message": "observability exception reported type=OperationalError",
                    "request_id": f"db-err-{i}",
                    "source": "django.request",
                    "exception_type": "OperationalError",
                }
            ),
            "host": "contabo-c-replay",
            "container_name": "nax9srpks6z7w1jgpebiuwuo-20270101T090717",
        }
        for i in range(45)
    ]
    _inject_vl(real_website_errors)

    def _contabo_c_firing():
        rows = {r.get("host"): int(r["err_count"]) for r in _query_vl(burst_expr)}
        if rows.get("contabo-c-replay", 0) >= 55:
            return rows
        return None

    firing = eventually(_contabo_c_firing, timeout=20)
    assert firing["contabo-c-replay"] == 55
