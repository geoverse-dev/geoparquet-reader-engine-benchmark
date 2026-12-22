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
        network = [
            int(row["network_bytes_transferred"])
            for row in selected
            if row.get("network_bytes_transferred")
        ]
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
                "cache_hits": sum(
                    int(row["cache_hits"]) for row in selected if row.get("cache_hits")
                ),
                "cache_misses": sum(
                    int(row["cache_misses"])
                    for row in selected
                    if row.get("cache_misses")
                ),
                "cache_bypass_bytes": sum(
                    int(row["cache_bypass_bytes"])
                    for row in selected
                    if row.get("cache_bypass_bytes")
                ),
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
    lines = [
        "# OpenPlanetData OSM benchmark report",
        "",
        f"Status: **{manifest['status']}**",
        "",
        f"Dataset: `{manifest['dataset']['resolved_url']}`",
        "",
        f"ETag: `{manifest['dataset'].get('etag')}`",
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
