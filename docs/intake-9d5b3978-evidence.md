# A10_service_p95_slow — faq-assistant@file (2026-12-30T07:28:11Z)

Intake `9d5b3978-125c-4ccf-b704-79ee8ed7cebd`,
alert `hub-oncall-alert:7fdea3ca-0ef5-4e32-8a77-1374207f932f`.
Fix commit `be2338014d7aee958faa92babc5967ffd59f2c6b` (CI run 52704488101 green).

## Root cause

`faq-assistant.dtcdev.click` went live on **contabo-b** at 2026-12-30T07:16:21Z:
Traefik dynamic config `/data/coolify/proxy/dynamic/faq-assistant.yml` created
then, `Host(faq-assistant.dtcdev.click)` → `faq-assistant@file` →
`http://10.0.1.1:19741` (`responseHeaderTimeout: 55s`). There are zero
VictoriaLogs rows and zero Traefik series for this host before 07:16:35Z
(checked 2026-12-29 → 2026-12-30T07:16Z: no rows).

What drove p95 > 2.5s (VictoriaMetrics `:8428`, `traefik_service_*`,
host=contabo-b, instance 10.100.0.2:8082):

- p95[5m] pinned at the 5s top bucket from 07:18Z; p50 ~0.09s; avg 0.9–2.2s.
- 07:00–07:18 counter increases are dominated by `499 GET` (21 req, avg 7.75s —
  clients aborting) from the first-minute flood.
- 07:18–07:23 (105 req): `501 HEAD` 60 (avg 0.47s), `200 GET` 23 (avg 0.74s),
  `200 POST` 5 (avg 4.27s), `404 GET` 13 (avg 0.07s), `401 POST` 3.
- 07:23–07:28 (19 req): `200 GET` 12 (avg 1.65s), `200 POST` 2 (avg 6.18s),
  `499 GET` 1 (10.0s).
- rate[10m] peaked at 0.89 req/s (07:19, VM extrapolation over the first
  samples; ~0.35 req/s real over 07:18–23), decaying to 0.07 by 07:33Z —
  above A10's 0.05 req/s floor throughout the firing window.

VictoriaLogs / Traefik access logs (`request_host="faq-assistant.dtcdev.click"`,
146 rows by 07:31Z, host=contabo-b, container=coolify-proxy):

- Clients: Claude-User scanner `104.244.74.39` ×60 (`/.env*` HEAD → 501,
  burst completing 07:18:32Z), l9scan `143.110.213.72` ×31 (fast 503 sweep
  from 07:17:30Z), monitor `135.181.114.209` ×29 (curl/python-requests),
  ~25 one-off scanners hitting `/`.
- Slow paths: `/` ×20 `499` avg 6.34s p95 14.89s (07:16–17 flood, clients
  give up while upstream queues), `/ask` ×9 avg 5.15s (all >2.5s),
  `/health` ×6 avg 7.65s (3× `499` at ~10–12s, 3× 200 at 3.6–6.2s),
  `/ready` ×14 avg 2.61s. Median overall stays ~0.09s because scanner
  404/501/503 replies are fast.

Upstream service state (contabo-b, systemd):

- Backend is `faq-http.service` on the socket-activated listener
  `10.0.1.1:19741` (`faq-http.socket`, Backlog=16, only proxy IP
  10.0.1.11 allowed), created 07:16:21Z together with the Traefik config.
- The HTTP adapter (`/opt/faq-runtime/app.py`, `common.serve(workers=4,
  idle=15)`) **exits after 15s idle**; the provider broker
  (`faq-model.service`, `serve(workers=4, idle=60)`) after 60s. Every
  isolated request therefore pays a cold start: sha256 of the 14M search
  index + imports + `handler._index()` load *before* the first connection
  is accepted (journal: service start/stop churn every ~20–70s, CPU
  1.7–5.5s per activation; start-limit hit at 07:25:58Z under the scanner
  burst: `service-start-limit-hit`, socket re-listened 07:26:04Z).
- Measured 2026-12-30T07:53Z via the public hostname: `/ready` cold
  **1.68s**, immediate repeat warm **0.23s**, again cold **1.69s** after
  20s idle. The monitor's ~60s interval always lands cold.
- `/ask` (POST, secret-gated) = cold start + broker → OpenAI
  `QueryRewrite` (gpt-4o-mini) + `RagAnswer` (gpt-5.4-mini) sequentially,
  4.2–8.4s observed; broker provider timeout 8s, app deadline 24s.
  LLM latency is inherent, not a Traefik timeout issue
  (`responseHeaderTimeout: 55s` was never approached by a 200).

Not the 07:23Z contabo-c reboot: contabo-c rebooted at 07:22:56Z
(`container_start_time_seconds{host=contabo-c}`; its VL minute count dips
to 19 at 07:22 then recovers) — it is the website-edge host. faq-assistant
runs on contabo-b: Traefik `process_start_time_seconds` 2026-12-07,
`up{job="traefik"}` and `up{job="node",host="contabo-b"}` = 1 at
07:18/07:23Z and now, and the slowness onset (07:16–18Z) precedes the
reboot by ~6 minutes. No correlation.

## A10 rule bug and fix

The deployed A10 hysteresis or-branch (`ALERTS{firing} and p95 > 2.0`)
carried **no traffic floor**, unlike the fire leg (`p95 > 2.5` and
rate[10m] >= 0.05). Once the go-live burst aged out, the alert would have
stayed FIRING indefinitely on trickle traffic: one cold monitor `/ready`
per minute keeps the 5m quantile > 2.0s forever (all such requests fall
in the (1.2, 5] bucket, so interpolated p95 reads ~4.8s). The dev rule's
own annotation already promised "resolves when … traffic drops below the
floor" — the expression never implemented it.

Fix (`be23380`): both hysteresis branches now require the same
`rate(traefik_service_requests_total[10m]) >= 0.05` floor as their fire
leg (`configs/vmalert/rules-vm.yml`); declarative mirror updated
(`alerts/rules.yaml` recover_expr + comment). Regression coverage:
vmalert-tool Case 7 in `tests/fixtures/a10-unittest.yml`
(busy-slow fires → trickle-slow resolves although p95 stays > 2.5s) and
floor-count assertions in `tests/test_latency.py`.

Verified:

- Local: `pytest tests/test_latency.py` 9 passed;
  `vmalert-tool:v1.115.0 unittest --files tests/fixtures/a10-unittest.yml`
  SUCCESS.
- CI on `be23380…`: run 52704488101 green (biz-metrics + all vmalert
  unittests incl. A10 + docker alert drills).
- Deployed surgically to contabo-obs: the live
  `/data/obs/rules/rules-vm.yml` predates `c81f208` (Dapier F4 rules, not
  yet deployed by that owner), so only the A10 blocks were patched in
  place (backup `rules-vm.yml.bak-20261230-a10floor-9d5b3978`), YAML
  re-validated (floor-count=2 per A10 rule), `obs-vmalert-vm` recreated
  (`--no-deps --force-recreate`). Rules API: both A10 rules
  `state=inactive, health=ok, 0 active alerts`. Alertmanager: 0 A10
  alerts at 07:52Z (pre-restart alert expired via `resolve_timeout: 5m`);
  VM `ALERTS{A10_service_p95_slow,service="faq-assistant@file"}` instant
  query empty at 07:52Z.

## Current health

At 2026-12-30T07:51Z (VictoriaMetrics `:8428`):

- `rate[10m]` all codes = **0.023 req/s**, 2xx-only = 0.020 req/s —
  below A10's 0.05 req/s real-traffic floor.
- Ongoing traffic is essentially only the deploy monitor
  (`135.181.114.209`, `/ready` every ~60s, 1.4–1.9s cold) plus sporadic
  internet scanners. Real user traffic ≈ 0 so far.
- Raw p95[5m] still reads 4.75–5.0 (top bucket) at this trickle rate for
  the structural reason above: with ~100% of window requests being cold
  `/ready` calls in (1.2, 5], histogram interpolation yields ~4.8s even
  though measured durations are 1.4–1.9s. p95 <= 2.0s would require
  >~74% of requests at <= 1.2s (warm hits), which cannot happen at
  1 req/min against a 15s-idle socket-activated service. Under A10's own
  definition (p95 > 2.5s sustained 10m **and** >= 0.05 req/s) the service
  is resolved and does not fire.

Flagged for the faq-assistant owner (their design, not changed here):
the adapter exits 15s after idle while its own `/ready` comment assumes
"repeat probes are cheap" from the cached index; the monitor interval
(~60s) beats that idle every time. Raising the http idle (or keeping the
service warm) would make `/ready` ~0.2s and raw p95 <= 2.0s at trickle
rates; `/ask` LLM latency (4–8s) will still exceed 2.5s whenever real
`/ask` traffic sustains >= 0.05 req/s, which A10 will then report.
