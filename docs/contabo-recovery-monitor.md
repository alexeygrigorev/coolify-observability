# Contabo recovery and public availability monitoring

The monitor runs as the operator from `/etc/cron.d/contabo-recovery-monitor` on Hetzner. It uses Relay and falls back to the configured direct alert SMTP account for the shared operations inbox. Alerts are sent when a check first fails and when it recovers. Continuing failures repeat after six hours when the check next runs. Separate state and log files are under `~/.local/state/contabo-recovery-monitor/`.

| Mode | Schedule (Europe/Berlin) | Verification |
|---|---|---|
| public | Every 2 minutes | Reaches the four active public HTTPS routes from Hetzner. Alerts after two failed polls. |
| recovery | Every 15 minutes | Checks AISHL and Relay dump sizes and freshness against S3 (allowing a 10-minute upload grace when a fresh confirmed local/S3 dump under 36 hours exists), both WAL upload tips, and the weekly logical restore outcome. Reports a missed Sunday run after a two-hour grace. |
| smtp | Hourly at :23 | Checks Alertmanager readiness, reload, receiver routing and new email errors. Sends only to the AWS mailbox simulator to validate SMTP acceptance of DATA. Probes the ops envelope and resets it before sending any content to ops. |
| archive | Daily at 07:42 | Checks current S3 physical base artifacts and WAL key continuity on both stacks from the base anchor. |
| pitr | Tuesday at 03:15 | Uses the current Storagebox physical copies to replay each stack, in turn, through the first normal WAL rollover. Checks free scratch space before starting. |
| watch | Every 5 minutes on Contabo-a | Alerts if the Hetzner checks stop producing heartbeats. Its schedule is `/etc/cron.d/contabo-recovery-monitor-watch`. |

The live Website dump is monitored by the incident-gated Coolify healthcheck on contabo-c.

The checker is installed as `~/.local/bin/contabo-recovery-monitor` on each host. Use `contabo-recovery-monitor MODE --dry-run` to report check outcomes without paging or updating state. In SMTP mode, dry-run stops before DATA. PITR dry-run still runs an isolated recovery against the mirror. No change to Route 53 is required to run the public probes.

The public probes use the existing external host and HTTPS paths. They provide an independent location relative to Contabo. Route 53 checks additionally aggregate multiple AWS locations. Keep the two systems in parallel while evaluating the replacement. The S3 metadata check and bounded PITR check cover different failure modes. Archive validation checks object presence, and the replay check actually restores a bounded interval on the separate host.

Schedules are owner-managed cron entries. Changing a schedule may require adjusting the corresponding freshness window in the script. To disable a check, remove its cron line and its corresponding heartbeat expectation. Both failure and recovery alerts currently use the shared ops inbox.
