# Weekly Contabo Telegram report

Hetzner runs `~/.local/bin/weekly-contabo-report` at 09:00 Monday, Europe/Berlin, from `/etc/cron.d/weekly-contabo-report`. The collector uses the production dump and WAL logs and verifies S3 object metadata with the existing backup IAM principal. It also reads both vmalert evaluators, VictoriaMetrics firing-series history, and host monitor logs. The restore time covers the combined four-database drill. A failed attempt shows time to failure.

The Dapier webhook `weekly-contabo-digest` uses the existing `alexey-dataops-assistant` Telegram connection. Dapier stores the private destination under the workflow's `private_chat_id` key and checks the chat type before dispatch. The child workflow has no registered webhook. Only an acknowledged Telegram message advances the receipt on Contabo-a. The scheduler stores the dedicated Dapier webhook bearer credential in `~/.config/weekly-contabo-report/webhook-token` with owner-only access.

Contabo-a runs its own daily check at 13:00 Europe/Berlin from `/etc/cron.d/weekly-contabo-report-deadman`. A missing receipt for the current week alerts the operations mailbox through the existing Relay maintenance transport. It suppresses a repeat after Relay accepts the warning. Its state and logs are in `~/.local/state/weekly-contabo-report`, independent of the scheduler machine.

Run `~/.local/bin/weekly-contabo-report --dry-run` on Hetzner to review the current message. On Contabo-a, add `--dry-run` to the dead-man command to check without paging. Alert episodes use firing samples and current evaluator state. Host monitor rows count logged notifications and recoveries, so repeat notifications are included. Sources that fail to return data are named in the report. An S3 HEAD confirms presence and size, and it does not constitute a recovery test.

To change the delivery time, edit the Hetzner cron entry and keep the Contabo-a deadline after it. Adjust the `--deadman` argument if postponing the rollout to a later ISO week. To disable the service, comment out both cron entries and disable or remove the dedicated Dapier webhook. Existing backup jobs and Telegram bot connections are shared.
