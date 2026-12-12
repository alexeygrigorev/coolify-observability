# Chunk 2 (t4280u) — Cross-App UF 5xx, Generalized F4, cAdvisor Fix, 9-App Blackbox, Inhibition — Live Evidence (2026-12-12)

Intake: `99a0d2f3-4d9f-4bef-9d0f-f9307304e596`. Builds on sibling `3a0591a2`
(website-only UF/F4) without duplicating website rules: the website legs are
unified into the cross-app rules; `UF_site_5xx_any` is renamed `UF_app_5xx_any`.

## Rules changed

`configs/vmalert/rules-vl.yml` (group `obs-uf-user-flows`, `type: vlogs`, `interval: 5m`):
- `UF_user_flow_5xx` (`>=3` in 5m, `severity: critical`, `class: UF`,
  `user_facing: "true"`): matches shared Traefik access logs
  (`message="traefik_access"`, numeric `status>=500/<600`) across all 5 apps by
  request host (apex `datatalks.club` = website+course-platform, `aishippinglabs.com`,
  `relay.datatalks.club`, `mod.dtcdev.click`), grouped by `(host, app, flow, drill)`.
  Flow taxonomy is app-unique (`courses_register_finish`, `cmp_submit`, `cmp_api`,
  `auth_login`, `aisl_payment`, `aisl_stripe_webhook`, `relay_transactional`,
  `relay_campaign_send`, `relay_webhook`, `relay_unsubscribe`, `mod_api`, `mod_home`,
  `unmapped_critical` safety net). mod paths are the live-enumerated API surface
  (`/api/v1/reports|observations|deleted-messages|ban-requests`, `/`); the mapping
  order (mod/relay-specific before generic `^/api/.*`) is pinned by unit test.
- `UF_app_5xx_any` (`>=10` in 5m any path, same labels), grouped by `(host, app, drill)`.

`configs/vmalert/rules-vm.yml`:
- `F4_prod_service_no_healthy_backend` (new, `for: 1m`, `keep_firing_for: 5m`,
  `user_facing: "true"`): per-app traffic-in-30m `unless` zero healthy containers,
  grouped by `(host, service, drill)` + injected `app`. Hash prefixes are Coolify
  resource UUIDs, stable across redeploys (verified live). The health leg (not
  `traefik_service_server_up`) is deliberate: single-backend services such as
  `https-0-hrnx` expose NO `server_up` series, verified live.
- `F4_catchall_503_burst` (new, `>0.2` rps `502|503|504` on `catchall@file`,
  `for: 1m`, `keep_firing_for: 5m`, `user_facing: "true"`): hash-independent backstop.
- `A1_https_down`: `for: 1m→2m`, expr covers `blackbox-https(-auth)`, `user_facing: "true"`,
  obs-log route REMOVED → pages `prod-real` as the 2m backup to the dead-man.
- `A5_cadvisor_down`: `for: 2m→5m` + `keep_firing_for: 5m` (monitoring-gap, 1 mail/episode).
- `A2_disk_*` (6 rules): aggregated `min by (host, device)` so bind mounts of one
  filesystem emit ONE series; crit keeps 8%/10% hysteresis via self-`ALERTS` join.
- `F4_cpu_pressure_high`: `>0.3/3m → >0.65/15m` with `<0.50` recovery hysteresis.
- `user_facing: "true"` added to `F4_no_healthy_backend`, `F4_all_backends_down`,
  `F4_5xx_rate_high` (kept intact otherwise).

`configs/vm/prometheus.yml`: removed retired `https://prod.datatalks.club/`;
blackbox-https now probes 8 targets (website, courses, relay, AISL, ops, dapier,
hub, certificate `/index.html` — root is a CloudFront/S3 403, `/index.html` is the
verified 200 canary); new `blackbox-https-auth` job probes `mod.dtcdev.click/`
(302) with the new `http_2xx_or_auth_redirect` module (also accepts 401);
`cadvisor` job `scrape_interval: 30s`, `scrape_timeout: 25s`.
Deliberately NOT probed: `agent-hub-vm` origin `:443` (no listener; HTTP `:80`
`/health` returns 200 and the node job scrapes it — hub TLS is covered by
`hub.dtcdev.click`).

`configs/alertmanager/alertmanager.yml.template`: `prod-real` subject renders
`[USER-FACING ...]` for `class=UF` + `user_facing=true`, `[OUTAGE ...]` for other
`user_facing=true` (F4/A1), else `[OBS ...]`; `dev-only` subject renders
`[OBS DRILL ...]` when `drill=true`; `inhibit_rules`: critical inhibits warning
on `(host, device)` and `(host, service)`; obs-log receiver removed.

`docker-compose.cadvisor.yml`: `--docker_only=true --housekeeping_interval=15s
--max_housekeeping_interval=30s` + trimmed `--disable_metrics` (kept
`--store_container_labels=false`: setting it true ballooned the contabo-a
`/metrics` payload to 61MB and broke scrapes — verified live, see below).

## Live install (contabo-a, 2026-12-12 ~19:37–20:10Z)

- `./scripts/install-obs-alerting.sh contabo-a` (backups kept on-host), recreated
  `blackbox`, `vmalert-vm`, `vmalert-vl`, `alertmanager`, restarted
  `victoria-metrics` once to load the new scrape config (SIGHUP did not reload it).
- vmalert APIs: all VM groups `health=ok` (incl. `F4_prod_service_no_healthy_backend`,
  `F4_catchall_503_burst`); VL group `obs-uf-user-flows` `health=ok`.
  All 22 VM targets `up` (10 blackbox probes incl. 9 new + canary).
  `probe_success==1` on all 9 new targets; TLS expiries 71–197d (mod 71.5d, no H5 fire).
- cAdvisor flags applied on contabo-a + contabo-b (`obs-cadvisor` recreated);
  `up{job="cadvisor"}==1` both hosts, scrape duration 7–8s (< 25s timeout).

## Synthetic drill evidence (`drill=true`, UTC, no prod traffic touched)

| Time | Event |
| --- | --- |
| 20:12:53 | VM drill inject: relay traffic (no healthy container) + catchall 503s @0.25rps |
| 20:14:29 | `F4_prod_service_no_healthy_backend` (relay drill) + `F4_catchall_503_burst` FIRING |
| ~20:28–20:33 | VL drill inject: 10× AISL `/webhooks/stripe` 500 + 3× relay transactional 503 + 3× mod `/api/v1/reports` 500 + 3× CMP submit 500 (all `drill=true`) |
| 20:34:02 | `UF_user_flow_5xx` FIRING (aisl_stripe_webhook 10, relay_transactional 3, mod_api 3, cmp_submit 3) + `UF_app_5xx_any` FIRING (aisl 10) |
| 20:36:22 | Healthy drill container pushed → F4_prod drill leg clears |
| 20:39–20:44 | All drill rows aged out; `UF_*` inactive at 20:44:02 eval, F4 drill inactive |
| 20:46:54 | AM: 4 active, 0 drill (pre-existing routine: hetzner/agent-hub-vm disk, load) |

Routing proof (Alertmanager nflog on contabo-a + email counter 4→27):
- `{drill="true"}:F4_prod_service_no_healthy_backend` → `dev-only`
- `{drill="true"}:F4_catchall_503_burst` → `dev-only`
- `{drill="true"}:UF_user_flow_5xx` (contabo-a + contabo-b) → `dev-only`
- `{drill="true"}:UF_app_5xx_any` → `dev-only`
- Real `F4_*`/`A1_https_down` → `prod-real`; warnings → `dev-only`.
- Live inhibition: `A2_disk_crit` active + `A2_disk_warn` suppressed on the same
  hosts (agent-hub-vm, hetzner) — critical inhibits warning on `(host, device)`.
- `contabo-recovery-monitor --dry-run public`: `public: all checks passed`
  (retired `prod.datatalks.club` gone; prior `streak=1136` cleared).

## Self-inflicted false-positive window (documented)

Setting `--store_container_labels=true` (spec text) exploded the contabo-a
cAdvisor `/metrics` payload to 61MB; scrapes stalled and `container_health_state`
vanished for contabo-a ~20:05–20:17Z, which tripped the real (non-drill) F4_prod
and F4_no_healthy_backend legs → correctly routed `prod-real` (dev@ only).
Reverted to `false` on both hosts at ~20:17Z (payload 832KB, health series back
within minutes); all real legs resolved by ~20:23Z (5m `keep_firing_for` hold).
Repo records `false` with rationale; the GAP-05 flag list is otherwise applied.

## Rebase alignment + guarded-rule second drill (21:10Z)

A parallel agent fixed the same false-page class on the sibling rule
(`F4_no_healthy_backend`) with a cadvisor-up guard + Traefik serving veto +
`for: 3m` + `A5_cadvisor_down`/`A5_cadvisor_signal_degraded` inhibits (the
latter two already reference `F4_prod_service_no_healthy_backend`). This
intake adopts the same guards on the generalized rule (veto matches on
`(host, app, drill)` so `drill=true` legs stay isolated) and unions the
inhibit rules (4 total: 2 cadvisor→F4 + 2 critical→warning).

Second live drill on the guarded rule (synthetic relay drill traffic,
20:59:35Z): pending per `for: 3m` → FIRING 21:04 → healthy drill container
pushed 21:04:22Z → inactive by 21:09:50Z (5m `keep_firing_for` hold); nflog
confirms `dev-only` routing. Only the drill leg ever fired; all five real
app legs stayed silent (Traefik serving veto + cadvisor-up guard hold).

## Pre-existing findings (not this intake's scope, no action taken)

- `agent-hub-vm` `/dev/root` ~4% free → `A2_disk_crit` active (visible since the
  node target landed today); hetzner `/dev/nvme1n1` also crit-active.
- First UF eval after VL inject (20:29:02) missed rows that became searchable
  seconds later; the 20:34:02 eval fired. Direct-query proof of the same
  expression was positive throughout — eval-timing, not a rule defect.
- `certificate.datatalks.club/` is a CloudFront/S3 403 for all probed paths
  except `/index.html` (200) — used as the TLS canary.
