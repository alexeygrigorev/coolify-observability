# DB queries / site requests ratio (intake 1b449105, t4491u)

Deployed commit on main: `c823247e99269334422577b2fae0d21b1181d4da` (CI green on that SHA; rules copied to /data/obs/rules on contabo-a with timestamped `.bak-*-t4491u` backups, vmalert-vl/vm containers restarted because the single-file bind mount keeps the old inode).

## Monitoring link
No Grafana is published. The view is VictoriaMetrics vmui on contabo-a (not public): `ssh -L 8428:127.0.0.1:8428 contabo-a`, then http://127.0.0.1:8428/vmui/ with `?g0.expr=` set to:
`dtc_web_requests_per_min` (requests/min), `dtc_web_db_queries_per_min` (SQL statements/min), `dtc_web_db_queries_per_request_10m` (overall ratio), `topk(10, dtc_web_route_db_queries_per_request_15m and on(route) dtc_web_route_requests_15m >= 20)` (per route).
Static snapshot: `python3 scripts/dtc_db_ratio_report.py --ssh contabo-a -o dtc-db-ratio.html`. Details: `docs/db-query-ratio.md`.

## Existing vs new
Traefik request-rate series existed but were not reused: ratio numerator and denominator come from the same access-log lines (per-request `db_n`, rolling web containers d18v*/nax9*), recorded by vmalert-vl (`obs-dtc-db-ratio-record`, 1m) into VM; ratios and alert in `obs-dtc-db-ratio` (rules-vm.yml). Background DB work (worker/cron) is not included.

## Current numbers (14 Dec ~20:30 Berlin, live)
Overall trailing-10m ratio **1.33** (~160 requests/min, ~201 DB statements/min). Top routes by queries/request (15m, n>=20):
1. event Q&A questions API `/events/<id>/<slug>/qna/api/questions/` 5.06 (n=49)
2. `/internal/jobs/run` 4.35 (n=20)
3. course homework page `/courses/<course>/<cohort>/homework/<hw>` 3.51 (n=59)
4. cohort page `/courses/<course>/<cohort>` 0.84 (n=45)
(only 4 routes reach n>=20 in the window; lower-n routes such as onboarding action 5.9 and account welcome 6.0 are visible without the filter.)

## Alert
`DB1_queries_per_request_high`: ratio > 5 over trailing 10m, >=100 requests, for 2m, severity critical.
- vmalert-tool unit test `tests/fixtures/db1-queries-per-request-unittest.yml` (CI step): quiet at ratio 1, fires at 8.0, resolves after. Passed locally and in CI.
- Live routing: `amtool config routes test` on the prod alertmanager gives `prod-real` for severity=critical class=DB1 (same as A2_disk_crit). A synthetic drill alert (drill=true) posted to prod alertmanager appeared with receiver `dev-only`. No test threshold left in prod.
- Recipients: the prod alertmanager config only has dev@dtcdev.click for all email receivers (no alexey@datatalks.club anywhere, same for every other alert); I did not change receivers.
