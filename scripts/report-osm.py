#!/usr/bin/env python3
"""Generate deterministic offline Markdown/HTML summaries from an OSM run."""

import argparse
import csv
import html
import json
import statistics
from pathlib import Path


def report(run_dir):
    manifest = json.loads((run_dir / "manifest.json").read_text())
    with (run_dir / "trials.csv").open(newline="") as handle:
        trials = list(csv.DictReader(handle))
    groups = {}
    for row in trials:
        groups.setdefault((row["reader"], row["operation"]), []).append(
            float(row["total_ms"])
        )
    summary = []
    for (reader, operation), values in sorted(groups.items()):
        ordered = sorted(values)
        p95 = ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]
        selected = [
            row
            for row in trials
            if row["reader"] == reader and row["operation"] == operation
        ]
        def integer(row, field):
            value = row.get(field)
            return int(value) if value not in (None, "") else None

        def mean(field):
            numbers = [integer(row, field) for row in selected]
            numbers = [value for value in numbers if value is not None]
            return statistics.mean(numbers) if numbers else ""

        network = [
            value
            for value in (integer(row, "network_bytes_transferred") for row in selected)
            if value is not None
        ]
        def distinct(field):
            return ",".join(sorted({
                row[field] for row in selected if row.get(field)
            }))
        summary.append(
            {
                "reader": reader,
                "operation": operation,
                "samples": len(values),
                "median_ms": statistics.median(values),
                "mean_ms": statistics.mean(values),
                "min_ms": min(values),
                "max_ms": max(values),
                "p95_ms_descriptive": p95,
                "median_network_bytes": statistics.median(network) if network else "",
                "mean_http_requests": mean("http_requests"),
                "mean_network_bytes": mean("network_bytes_transferred"),
                "mean_requested_bytes": mean("requested_bytes"),
                "mean_overfetch_bytes": mean("overfetch_bytes"),
                "mean_logical_range_requests": mean("logical_range_requests"),
                "mean_single_range_calls": mean("single_range_calls"),
                "mean_batch_range_calls": mean("batch_range_calls"),
                "mean_coalesced_requests": mean("coalesced_requests"),
                "cache_hits": sum(
                    integer(row, "cache_hits") or 0 for row in selected
                ),
                "cache_misses": sum(
                    integer(row, "cache_misses") or 0 for row in selected
                ),
                "cache_bypass_calls": sum(
                    integer(row, "cache_bypass_calls") or 0 for row in selected
                ),
                "cache_bypass_bytes": sum(
                    integer(row, "cache_bypass_bytes") or 0 for row in selected
                ),
                "transport_profile": distinct("transport_profile"),
            }
        )
    with (run_dir / "summary.csv").open("w", newline="") as target:
        writer = csv.DictWriter(
            target,
            fieldnames=summary[0].keys()
            if summary
            else ["reader", "operation", "samples"],
        )
        writer.writeheader()
        writer.writerows(summary)
    plan = manifest.get("plan", {})
    protocol_lines = []
    if plan.get("transport_profile"):
        protocol_lines = [
            "",
            f"Transport profile: `{plan.get('transport_profile')}` "
            f"(coalesce={plan.get('transport_coalesce')}, "
            f"gap={plan.get('transport_coalesce_gap_bytes')}, "
            f"max={plan.get('transport_coalesce_max_bytes')}, "
            f"parallelism={plan.get('transport_parallelism')})",
            "",
            f"Cache mode: `{plan.get('cache_mode')}` "
            f"(bytes={plan.get('cache_bytes')}, "
            f"max_read_bytes={plan.get('cache_max_read_bytes')})",
        ]
    lines = [
        "# OpenPlanetData OSM benchmark report",
        "",
        f"Status: **{manifest['status']}**",
        "",
        f"Dataset: `{manifest['dataset']['resolved_url']}`",
        "",
        f"ETag: `{manifest['dataset'].get('etag')}`",
        *protocol_lines,
        "",
        "## Summary",
        "",
        "| Reader | Operation | n | Median ms | Mean ms | p95 ms* |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for item in summary:
        lines.append(
            f"| {item['reader']} | {item['operation']} | {item['samples']} | {item['median_ms']:.3f} | {item['mean_ms']:.3f} | {item['p95_ms_descriptive']:.3f} |"
        )
    lines += (
        [
            "",
            "*Percentiles with small samples are descriptive only.",
            "",
            "## Limitations",
            "",
        ]
        + [f"- {value}" for value in manifest.get("limitations", [])]
        + [
            "",
            "Raw data: [trials.csv](trials.csv), [manifest.json](manifest.json), [plan.json](plan.json).",
            "",
        ]
    )
    markdown = "\n".join(lines)
    (run_dir / "report.md").write_text(markdown)
    (run_dir / "report.html").write_text(
        "<!doctype html><meta charset=utf-8><title>OSM benchmark</title><style>body{font:16px system-ui;max-width:1100px;margin:2rem auto}pre{white-space:pre-wrap}</style><pre>"
        + html.escape(markdown)
        + "</pre>"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run_dir", type=Path)
    report(parser.parse_args().run_dir)
