# DataTalks.Club production edge monitoring

Installed after the 30 December 2026 apex and www cutover. Scope is website service metrics and the www public HTTPS target. The original apex probe and the incident-gated website readiness check cover apex. The Hub probe, Alertmanager routing, mail delivery, public DNS and the shared Traefik process were untouched.

## What runs

- On contabo-c, the `website-edge-monitoring` Compose project in `/opt/website-edge-monitoring` forwards GET `/metrics` from Traefik’s private Docker port. It binds only `10.100.0.4:8082` and accepts only contabo-b's WireGuard address `10.100.0.2`.
- On contabo-b, the `website-edge-monitoring-relay` project in `/opt/website-edge-monitoring-relay` binds only `10.100.0.2:18082` and accepts only contabo-obs's WireGuard address `10.100.0.3`. Both peers can reach contabo-b. They have no direct WireGuard peer route to one another. The monitoring-only relay uses that existing topology.
- On contabo-obs, the `traefik-website-edge` scrape keeps only request counters and backend-up samples for `http-0-nax9srpks6z7w1jgpebiuwuov3-web-2567@docker`. A generated service change will be reported as missing metrics and requires an update to the exact selector. The HTTP router counters are disabled on contabo-c. The warning uses backend service counters, which exclude failures returned by a middleware before Traefik contacts the service.
- The existing `blackbox-https` job now checks `https://www.datatalks.club/` on the same HTTPS availability and certificate rules as apex and Hub. It follows redirects. A separate smoke check confirmed the www redirect points to apex.
- `obs-website-edge` adds warnings for missing telemetry and a 5xx ratio above 2% with at least five errors over five minutes, sustained for two minutes. Both use the existing `dev-only` receiver. A1 HTTPS outage alerts use the existing `prod-real` receiver. Both receivers address only `dev@dtcdev.click`. The current Dapier dev-mailbox workflow is the existing on-call ingest path.
- On contabo-b, the existing five-minute `coolify-healthcheck` cron checks the production website readiness URL and its JSON marker. The installed incident gate groups those checks under `website` and uses `alerts@dtcdev.click` to `dev@dtcdev.click`. The post-cutover readiness marker passed at 07:15:22 UTC. Website warnings and blackbox outage alerts have their own Alertmanager grouping.

## Verification

The exact live files on contabo-obs were patched from their pre-change versions. This preserved live drift from the repository, including existing Contabo target addresses. VictoriaMetrics and vmalert v1.115.0 dry-runs passed. The isolated vmalert rule fixture covered healthy traffic, another service’s errors, website 5xx and missing metrics. The live rule receives only website series. Both monitoring reloads returned HTTP 200 without restarting containers. VictoriaMetrics recorded `up=1`, 29 website request-counter series, and `probe_success=1` for both apex and www. At 07:19:09 UTC both new rules evaluated successfully and stayed inactive. Alertmanager showed zero active website F4 alerts.

Useful checks on contabo-obs:

```bash
curl -fsS http://127.0.0.1:8428/api/v1/targets
curl -fsS http://127.0.0.1:8880/api/v1/rules
sudo docker exec obs-alertmanager amtool config routes test \
  --config.file=/etc/alertmanager/alertmanager.yml --verify.receivers=dev-only \
  alertname=F4_website_edge_5xx_ratio severity=warning class=F4 host=contabo-c
```

Look for `job="traefik-website-edge"`, the www blackbox target and the two rules in `obs-website-edge`. Operators can check the public readiness endpoint with GET. WWW returns the canonical redirect. The contabo-c metrics endpoint refused a public connection and returned 403 from a non-relay source.

Receiver tests used the deployed Alertmanager config and sent no notification. The live Dapier workflow list confirmed `dev-mailbox` was On. The deployed receiver config and the workflow state establish the routing evidence. A live test email or inbox read was outside this change.

## Rollback

Contabo-obs holds the pre-change and candidate files at `/data/obs/incoming/website-edge-20261230/`. First remove the installed rule group and reload vmalert on loopback `127.0.0.1:8880/-/reload`. Remove the dedicated scrape job and the www target, then reload VictoriaMetrics on `127.0.0.1:8428/-/reload`. Preserve the mounted file inodes. The saved files can be restored in place if the live files still match the recorded candidates. If other edits landed, remove only the website additions. Verify the rest of the live rules and targets remain healthy.

Then run `sudo docker compose -f compose.relay.yml down` from the relay directory on contabo-b and `sudo docker compose down` from the forwarder directory on contabo-c. This stops only the website monitoring projects and preserves the external Coolify network.
