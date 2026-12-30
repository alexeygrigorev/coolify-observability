#!/usr/bin/env python3
"""Emit narrowly scoped YAML additions for repo or live observability configs."""

import argparse
from pathlib import Path

SCRAPE = """  # DataTalks.Club direct edge metrics, visible only to contabo-obs via WireGuard.
  - job_name: traefik-website-edge
    static_configs:
      - targets: ["10.100.0.2:18082"]
        labels: { host: contabo-c, proxy: coolify-proxy }
    metric_relabel_configs:
      - source_labels: [__name__, service]
        regex: 'traefik_service_(requests_total|server_up);http-0-nax9srpks6z7w1jgpebiuwuov3-web-2567@docker'
        action: keep

"""
WWW_TARGET = """      - targets:
        - https://www.datatalks.club/
        labels: { host: contabo-c, prober: blackbox }
"""
RULES = """
- name: obs-website-edge
  interval: 30s
  rules:
  - alert: F4_website_edge_metrics_missing
    expr: max(absent(up{job="traefik-website-edge"} == 1) or absent(traefik_service_requests_total{job="traefik-website-edge"}))
    for: 5m
    labels:
      severity: warning
      class: F4
      host: contabo-c
    annotations:
      summary: "Website Traefik metrics missing on contabo-c"
      description: "Check the WireGuard scrape, metrics forwarder and the configured website service label."
  - alert: F4_website_edge_5xx_ratio
    expr: |
      (
        sum(increase(traefik_service_requests_total{job="traefik-website-edge",code=~"5.."}[5m]))
        /
        sum(increase(traefik_service_requests_total{job="traefik-website-edge"}[5m]))
      ) > 0.02
      and sum(increase(traefik_service_requests_total{job="traefik-website-edge",code=~"5.."}[5m])) >= 5
    for: 2m
    keep_firing_for: 5m
    labels:
      severity: warning
      class: F4
      host: contabo-c
    annotations:
      summary: "Website Traefik backend 5xx ratio is elevated on contabo-c"
      description: "The website service exceeded 2% 5xx with at least five errors over five minutes. Check the website backend and independent public probes."
"""


def patch(text, kind):
    if kind == "rules":
        if "- name: obs-website-edge" in text:
            return text
        if not text.startswith("groups:") and "\ngroups:\n" not in text:
            raise ValueError("Expected a vmalert groups file")
        return text.rstrip() + "\n" + RULES

    marker = "  - job_name: blackbox-https\n"
    if text.count(marker) != 1:
        raise ValueError("Expected exactly one production blackbox HTTPS job")
    before, after = text.split(marker)
    if "job_name: traefik-website-edge" not in text:
        before += SCRAPE
    if "https://www.datatalks.club/" not in after.split("  - job_name:", 1)[0]:
        target_marker = "    relabel_configs:\n"
        if target_marker not in after.split("  - job_name:", 1)[0]:
            raise ValueError("Expected HTTPS relabeling after the target list")
        after = after.replace(target_marker, WWW_TARGET + target_marker, 1)
    return before + marker + after


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("scrape", "rules"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    print(patch(args.path.read_text(), args.kind), end="")


if __name__ == "__main__":
    main()
