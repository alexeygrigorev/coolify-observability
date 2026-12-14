#!/usr/bin/env python3
"""Static HTML snapshot of datatalks.club DB queries per site request.

Reads the series recorded by rules-vl.yml / rules-vm.yml (t4491u) from
VictoriaMetrics. Default VM is http://127.0.0.1:8428; with --ssh HOST the
queries run as curl on that host (VM is not published).

    python3 scripts/dtc_db_ratio_report.py --ssh contabo-a -o dtc-db-ratio.html
"""
from __future__ import annotations

import argparse
import html
import json
import subprocess
import urllib.parse
import urllib.request

MIN_ROUTE_REQUESTS = 20


def query(vm: str, ssh: str | None, expr: str) -> list[dict]:
    url = f"{vm}/api/v1/query?" + urllib.parse.urlencode({"query": expr})
    if ssh:
        raw = subprocess.run(["ssh", ssh, "curl", "-s", f"'{url}'"], check=True, capture_output=True, text=True).stdout
    else:
        raw = urllib.request.urlopen(url, timeout=30).read().decode()
    return json.loads(raw)["data"]["result"]


def scalar(vm: str, ssh: str | None, expr: str) -> float | None:
    res = query(vm, ssh, expr)
    return float(res[0]["value"][1]) if res else None


def fmt(value: float | None, digits: int = 2) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def render(vm: str, ssh: str | None) -> str:
    ratio = scalar(vm, ssh, "dtc_web_db_queries_per_request_10m")
    req_pm = scalar(vm, ssh, "avg_over_time(dtc_web_requests_per_min[10m])")
    db_pm = scalar(vm, ssh, "avg_over_time(dtc_web_db_queries_per_min[10m])")
    routes = query(
        vm,
        ssh,
        f"topk(15, dtc_web_route_db_queries_per_request_15m and on (route) dtc_web_route_requests_15m >= {MIN_ROUTE_REQUESTS})",
    )
    counts = {r["metric"]["route"]: float(r["value"][1]) for r in query(vm, ssh, "dtc_web_route_requests_15m")}
    rows = "".join(
        f"<tr><td>{html.escape(r['metric']['route'])}</td><td>{float(r['value'][1]):.2f}</td>"
        f"<td>{counts.get(r['metric']['route'], 0):.0f}</td></tr>"
        for r in sorted(routes, key=lambda r: -float(r["value"][1]))
    )
    return f"""<!doctype html><meta charset=utf-8><title>datatalks.club DB queries per request</title>
<style>body{{font:14px sans-serif;margin:2em}}td,th{{padding:2px 10px;text-align:left}}</style>
<h1>datatalks.club: DB queries per site request</h1>
<p>Overall (trailing 10m): <b>{fmt(ratio)}</b> (alert above 5) &mdash; site requests/min {fmt(req_pm, 1)},
DB statements/min {fmt(db_pm, 1)}. Per-request db_n only; background DB work excluded.</p>
<h2>Top routes by queries per request (15m, at least {MIN_ROUTE_REQUESTS} requests)</h2>
<table><tr><th>route</th><th>queries/request</th><th>requests</th></tr>{rows}</table>"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--vm", default="http://127.0.0.1:8428")
    parser.add_argument("--ssh", help="run the VM queries via curl on this host")
    parser.add_argument("-o", "--output", default="dtc-db-ratio.html")
    args = parser.parse_args()
    with open(args.output, "w") as fh:
        fh.write(render(args.vm, args.ssh))
    print(f"wrote {args.output}")


if __name__ == "__main__":
    main()
