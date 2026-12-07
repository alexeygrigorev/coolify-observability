# User-Flow 5xx & Zero-Healthy-Backend Alerts — Live Install and Drill Evidence (2026-12-07)

Intake: `3a0591a2-6671-4c6b-bbf4-01ce0e1d9298` (`t4278u`, `t4279u`).

## Rules Added

1. **`configs/vmalert/rules-vl.yml`** — group `obs-uf-user-flows` (`type: vlogs`, `interval: 5m` so vmalert's automatic `_time:5m` window is 5 minutes):
   - **`UF_user_flow_5xx`** (`severity: critical`, `class: UF`): fires on `>= 3` HTTP 5xx responses in 5m from production website gunicorn access logs (`nax9srpks6z7w1jgpebiuwuo*` / `d18vjytnnuq6xyzi71ulnnhk*`) on critical user flows (`/courses/register/*`, `/accounts/signup*`, `/accounts/login*`, `/accounts/google/*`, `/academy/` signup/confirm, `/events/*/register`), grouped by `(host, flow, drill)`. Annotations include only the flow name, host, and count — no tokens, emails, or query strings.
   - **`UF_site_5xx_any`** (`severity: critical`, `class: UF`): fires on `>= 10` HTTP 5xx responses across any path in 5m on the production website containers, grouped by `(host, drill)`.
2. **`configs/vmalert/rules-vm.yml`** — group `obs-f4-infra-health` (`interval: 30s`):
   - **`F4_no_healthy_backend`** (`for: 1m`, `severity: critical`, `class: F4`): pages within 2 minutes when either (a) a production website service (`nax9*`/`d18v*`) had traffic in the last 15m and cAdvisor reports zero healthy containers (`container_health_state{name=~"nax9.*|d18v.*"} == 1` absent), or (b) Traefik sustains `> 0.5` 5xx/s over 1m on those website services. Grouped by `(host, drill)`.
   - **`F4_all_backends_down`**: retained, with its blind spot documented in comments (Traefik drops Docker-unhealthy containers from its pool rather than emitting `traefik_service_server_up == 0`, so the series disappears completely when all backends are unhealthy).

## Live Installation & Health Check (`contabo-a`)

- Installed via `./scripts/install-obs-alerting.sh contabo-a` at `2026-12-07T11:20:38Z`.
- Prior live configs backed up on-host with suffix `.bak-20261207T112038Z-4020692` (including `/data/obs/rules/rules-vm.yml.bak-20261207T112038Z-4020692`, `/data/obs/rules/rules-vl.yml.bak-20261207T112038Z-4020692`, `/data/obs/alertmanager/alertmanager.yml.bak-20261207T112038Z-4020692`).
- Recreated `vmalert-vm`, `vmalert-vl`, and `alertmanager` with `docker compose -f /data/obs/docker-compose.yml up -d --force-recreate --no-deps vmalert-vm vmalert-vl alertmanager`.
- Verified live `/api/v1/rules`:
  - `http://127.0.0.1:8880/api/v1/rules`: `F4_all_backends_down` (`health=ok`, `state=inactive`), `F4_no_healthy_backend` (`health=ok`, `state=inactive`).
  - `http://127.0.0.1:8881/api/v1/rules`: group `obs-uf-user-flows` (`interval=300`), `UF_user_flow_5xx` (`health=ok`, `state=inactive`), `UF_site_5xx_any` (`health=ok`, `state=inactive`).
  - `http://127.0.0.1:9093/api/v2/status`: healthy, uptime `2026-12-07T11:21:07.003Z`.

## Synthetic Drill Evidence (`drill=true`, UTC)

All drills used synthetic `drill=true` data injected into VictoriaLogs (`:9428/insert/jsonline`) and VictoriaMetrics (`:8428/api/v1/import/prometheus`) at `2026-12-07T11:21:54Z` — no production traffic, containers, or users were touched. All three alerts routed through Alertmanager receiver `dev-only` with `From: alerts@dtcdev.click`, `To: dev@dtcdev.click` only (no `Cc`/`Bcc`).

| Rule | Phase | Timestamp (UTC) | Receiver | To / Cc | RFC 5322 Message-ID | Dapier Inbox Event ID |
| --- | --- | --- | --- | --- | --- | --- |
| `F4_no_healthy_backend` | FIRING | `2026-12-07T11:23:19Z` | `dev-only` | `dev@dtcdev.click` / none | `<010001a2503e738c-8b001570-0ce9-458e-a072-dc80d36058c6-000000@email.amazonses.com>` | `6ce777ec7e6ceaca6b38189c4b34576cecbf38208b993b3a61378f83e0e5e38c` |
| `F4_no_healthy_backend` | RESOLVED | `2026-12-07T11:28:19Z` | `dev-only` | `dev@dtcdev.click` / none | `<010001a250430685-f8834f26-b71c-4533-b3ca-ef8db4ec74ec-000000@email.amazonses.com>` | `89980bc5f86f812a14a5e10c8ece9a2b00ab71ee89362251741e47df92bfac84` |
| `F4_no_healthy_backend` (episode 2) | FIRING | `2026-12-07T11:33:19Z` | `dev-only` | `dev@dtcdev.click` / none | `<010001a250479a1a-c5c6f001-2f59-44bf-9347-a2bc5de35c42-000000@email.amazonses.com>` | `1d1988cbd9f6df04aff91767c5d8f8f76c07d8b2429e2cfdbd908fcb0850d4bd` |
| `F4_no_healthy_backend` (episode 2) | RESOLVED | `2026-12-07T11:38:19Z` | `dev-only` | `dev@dtcdev.click` / none | `<010001a2504c2e80-044b1d0f-8261-487b-b1d4-7b40c319b2ee-000000@email.amazonses.com>` | `8e0fa9e8501ec2f5b13d1c8c8cbdfbc66a26fb0c6c40c24113f8566a30425603` |
| `UF_user_flow_5xx` | FIRING | `2026-12-07T11:29:07Z` | `dev-only` | `dev@dtcdev.click` / none | `<010001a25043c049-380c98ec-01d9-46a6-9325-7123362a926a-000000@email.amazonses.com>` | `703f37788769bab517b6df50463abbee81b48a7ef6cd522994984708db773cd3` |
| `UF_user_flow_5xx` | RESOLVED | `2026-12-07T11:34:07Z` | `dev-only` | `dev@dtcdev.click` / none | `<010001a250485414-b6e3a97e-f56a-4155-94ce-fa85032b7793-000000@email.amazonses.com>` | `97f09be3508124efce81b6278ec57a3fed6e4a7255bb276a72f8436f4dca2cbf` |
| `UF_site_5xx_any` | FIRING | `2026-12-07T11:29:07Z` | `dev-only` | `dev@dtcdev.click` / none | `<010001a25043bfc3-786da7f6-6662-4132-a2e9-c4b0d8b1ad6f-000000@email.amazonses.com>` | `4764e58e46b60abacdf5a3f9547d2c6f8ff1d2702aeb91214ad39d8a9e29a6af` |
| `UF_site_5xx_any` | RESOLVED | `2026-12-07T11:34:07Z` | `dev-only` | `dev@dtcdev.click` / none | `<010001a250485448-98f58f77-ddf0-4a0b-8a35-158162eb5072-000000@email.amazonses.com>` | `05a24987235c365bb57a3c751e290a6e98833741b7498c57cf0d07e4be8b84c4` |

### Header & Privacy Verification

- `UF_user_flow_5xx` body confirmed clean: `firing UF_user_flow_5xx (UF) host=contabo-a: UF user-flow 5xx on courses_register_finish (contabo-a): 3 in 5m` — synthetic token (`drill-synthetic-token-*`) stripped and not present.
- Gmail searches across `alexey@datatalks.club`, `alexey.s.grigoriev@gmail.com`, and `orin@datatalks.club` for `(UF_user_flow_5xx OR UF_site_5xx_any OR F4_no_healthy_backend)` returned `0 messages` in all three accounts.
- Local Docker-suite equivalent added in `tests/test_user_flow_and_backend_alerts.py` (`5 passed in 47.45s`, plus `12 passed` across all `no_drill_stack` unit tests).
