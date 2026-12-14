# datatalks.club: DB queries per site request (t4491u)

Monitoring only. Source: per-request access log of the prod website web
containers (`route=`, `db_n=` = SQL statements across all DB aliases; see
`core/request_phases.py` in DataTalksClub/website). Background DB work (worker,
cron, other containers) is not in `db_n`.

## Series (VictoriaMetrics on contabo-a)

| Series | Meaning |
|---|---|
| `dtc_web_requests_per_min` | site HTTP requests per minute (from the same access log) |
| `dtc_web_db_queries_per_min` | SQL statements per minute (sum of `db_n`) |
| `dtc_web_route_requests_per_min{route}` / `dtc_web_route_db_queries_per_min{route}` | same, per route template |
| `dtc_web_db_queries_per_request_10m` | overall ratio, trailing 10 min |
| `dtc_web_route_db_queries_per_request_15m{route}` | per-route ratio, trailing 15 min |
| `dtc_web_route_requests_15m{route}` | per-route request count in the same window (ignore low n) |

Recorded by `obs-dtc-db-ratio-record` (`configs/vmalert/rules-vl.yml`, LogsQL, 1m)
and `obs-dtc-db-ratio` (`configs/vmalert/rules-vm.yml`).

Pre-existing Traefik request-rate series (`traefik_router_requests_total`) were
not reused for the ratio: the numerator and denominator must come from the same
log lines to be comparable.

## Alert

`DB1_queries_per_request_high`: trailing-10m ratio > 5, at least 100 requests in
the window, `for: 2m`, severity critical. Alertmanager routes it to the
`prod-real` receiver like other critical alerts. Unit test:
`tests/fixtures/db1-queries-per-request-unittest.yml` (run in CI with
`vmalert-tool`).

## How to open the view

VM is not published; tunnel it: `ssh -L 8428:127.0.0.1:8428 contabo-a`, then open
in vmui (http://127.0.0.1:8428/vmui/):

- overall ratio: `?g0.expr=dtc_web_db_queries_per_request_10m`
- requests/min: `?g0.expr=dtc_web_requests_per_min`
- DB statements/min: `?g0.expr=dtc_web_db_queries_per_min`
- top routes: `?g0.expr=topk(10, dtc_web_route_db_queries_per_request_15m and on(route) dtc_web_route_requests_15m >= 20)`

Static snapshot: `python3 scripts/dtc_db_ratio_report.py --ssh contabo-a -o dtc-db-ratio.html`.
