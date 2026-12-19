# A2_node_exporter_absent contabo-a: stale host after the contabo-ci rename (d7b6391e)

## Symptom

`[OBS FIRING] A2_node_exporter_absent (A2) contabo-a` mail at 2026-12-18
02:08, 06:13, 10:18, 14:23, 18:28, 22:33 and 2026-12-19 02:38, 06:43 UTC
(every ~4h05m). No RESOLVED mail was ever sent. Prod probes stayed green.

## Root cause (read-only evidence, 2026-12-19 ~07:45 UTC, contabo-obs VM/vmalert APIs)

* contabo-a (`.163`, WireGuard `10.100.0.1`) was retired on 2026-12-16 and
  repurposed as **contabo-ci** (machine-management intake 96fdca46,
  `monitors/README.md`).
* The live `/data/obs/configs/vm/prometheus.yml` on contabo-obs was hand-edited
  2026-12-16 22:01-23:29 CET (backups `prometheus.yml.pre-ci0291`,
  `.pre-control0291`, `.befcp-final`). The node target `10.100.0.1:9100`
  went from `{host: contabo-a, role: apps}` to `{host: contabo-ci, role: ci}`.
* VM series history for `up{job="node",instance="10.100.0.1:9100"}`:
  `host=contabo-a` last seen 2026-12-16 21:20Z, `host=contabo-ci` first seen
  21:30Z. Since then the target has been `up=1`. The node_exporter never went
  down.
* The vmalert rule still matched `host="contabo-a"`, so
  `absent(up{job="node",host="contabo-a"})` = 1 permanently. vmalert reports
  the alert `firing` with `activeAt=2026-12-16T21:27:30Z`. It never resolves.
* The ~4h05m cadence comes from Alertmanager repeat notifications for that one
  continuously firing alert: `repeat_interval: 4h` plus `group_interval: 5m`
  (`configs/alertmanager/alertmanager.yml.template`). No job runs on contabo-a
  every ~4h05m.

## Fix

* `configs/vmalert/rules-vm.yml`: the contabo-a leg is now `host="contabo-ci"`
  (same target, new label).
* `configs/vm/prometheus.yml`: the node target label now matches the deployed
  `{host: contabo-ci, role: ci}`.
* `tests/test_vmalert_disk.py::test_node_absent_hosts_match_node_scrape_labels`
  requires the A2 rule hosts to equal the node-job host labels, so a rename
  can't change one without the other again.

## Deploy (contabo-obs, operator)

Apply **only** `configs/vmalert/rules-vm.yml` to `/data/obs/rules/rules-vm.yml`
on contabo-obs, then reload `obs-vmalert-vm` (`POST /-/reload` or restart the
container). The live scrape config already has `host=contabo-ci`.
The stale `contabo-a` alert resolves on the next evaluation, so one RESOLVED
mail is expected, and the `contabo-ci` leg stays inactive while `up==1`.

Do **not** run `scripts/install-obs-alerting.sh` unchanged for this:

* its default `HOST` is still `contabo-a`, which is now the CI box;
* it copies the repo `configs/vm/prometheus.yml` over the live one, and the
  live file has more 2026-12-16 hand edits that aren't in git yet
  (cadvisor/traefik targets moved to `contabo-ci-2` `10.100.0.5`, blackbox at
  `127.0.0.1:9116`, `host=contabo-obs` on the VM/VL/blackbox jobs, the
  `blackbox-https-canary` job dropped, agent-hub-vm scraped via
  `10.100.0.1:19100`). Reconcile that drift separately before the next full
  install.
