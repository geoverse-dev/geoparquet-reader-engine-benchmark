#!/usr/bin/env python3
"""Generate deterministic offline Markdown/HTML summaries from an OSM run."""

import argparse
import csv
import html
import json
import statistics
from pathlib import Path


def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered) - 1, int(round(fraction * (len(ordered) - 1)))))]


def integer(row, field):
    value = row.get(field)
    return int(value) if value not in (None, "") else None


def mean_field(rows, field):
    numbers = [integer(row, field) for row in rows]
    numbers = [value for value in numbers if value is not None]
    return statistics.mean(numbers) if numbers else ""


def distinct(rows, field):
    return ",".join(sorted({row[field] for row in rows if row.get(field)}))


def row_contaminated(row):
    for field in (
        "server_upstream_requests",
        "server_upstream_bytes",
        "server_upstream_cache_misses",
        "server_upstream_cache_waits",
    ):
        value = integer(row, field)
        if value is not None and value > 0:
            return True
    return False


def summarize(rows, keys):
    groups = {}
    for row in rows:
        groups.setdefault(tuple(row.get(key, "") for key in keys), []).append(row)
    summary = []
    for group_key, selected in sorted(groups.items()):
        values = [float(row["total_ms"]) for row in selected]
        network = [
            value
            for value in (integer(row, "network_bytes_transferred") for row in selected)
            if value is not None
        ]
        record = dict(zip(keys, group_key))
        record.update(
            {
                "samples": len(values),
                "median_ms": statistics.median(values),
                "p50_ms": statistics.median(values),
                "mean_ms": statistics.mean(values),
                "min_ms": min(values),
                "max_ms": max(values),
                "p95_ms_descriptive": percentile(values, 0.95),
                "median_network_bytes": statistics.median(network) if network else "",
                "mean_http_requests": mean_field(selected, "http_requests"),
                "mean_network_bytes": mean_field(selected, "network_bytes_transferred"),
                "mean_requested_bytes": mean_field(selected, "requested_bytes"),
                "mean_overfetch_bytes": mean_field(selected, "overfetch_bytes"),
                "mean_logical_range_requests": mean_field(selected, "logical_range_requests"),
                "mean_single_range_calls": mean_field(selected, "single_range_calls"),
                "mean_batch_range_calls": mean_field(selected, "batch_range_calls"),
                "mean_coalesced_requests": mean_field(selected, "coalesced_requests"),
                "mean_server_http_requests": mean_field(
                    selected, "server_http_requests"
                ),
                "mean_server_requested_bytes": mean_field(
                    selected, "server_requested_bytes"
                ),
                "mean_server_transferred_bytes": mean_field(
                    selected, "server_transferred_bytes"
                ),
                "mean_server_upstream_requests": mean_field(
                    selected, "server_upstream_requests"
                ),
                "mean_server_upstream_bytes": mean_field(
                    selected, "server_upstream_bytes"
                ),
                "mean_server_upstream_cache_hits": mean_field(
                    selected, "server_upstream_cache_hits"
                ),
                "mean_server_upstream_cache_misses": mean_field(
                    selected, "server_upstream_cache_misses"
                ),
                "mean_server_upstream_cache_waits": mean_field(
                    selected, "server_upstream_cache_waits"
                ),
                "contaminated_samples": sum(
                    1 for row in selected if row_contaminated(row)
                ),
                "cache_hits": sum(integer(row, "cache_hits") or 0 for row in selected),
                "cache_misses": sum(integer(row, "cache_misses") or 0 for row in selected),
                "cache_bypass_calls": sum(
                    integer(row, "cache_bypass_calls") or 0 for row in selected
                ),
                "cache_bypass_bytes": sum(
                    integer(row, "cache_bypass_bytes") or 0 for row in selected
                ),
                "transport_profile": distinct(selected, "transport_profile"),
                "transport_effective": distinct(selected, "transport_effective"),
                "cache_profile": distinct(selected, "cache_profile"),
                "configuration_arm": distinct(selected, "configuration_arm"),
            }
        )
        summary.append(record)
    return summary


def phase_for(row):
    repetition = row.get("repetition")
    if repetition in (None, ""):
        repetition = "0"
    repetition = int(repetition)
    try:
        warmups = int(row.get("run_warmups") or 0)
    except ValueError:
        warmups = 0
    if repetition == 0:
        return "warm-first-measured" if warmups else "cold-first-pass"
    profile = row.get("cache_profile", "")
    if profile == "cache-off":
        return "repeat-cache-off"
    return "warm-repeat"


def report(run_dir):
    manifest = json.loads((run_dir / "manifest.json").read_text())
    with (run_dir / "trials.csv").open(newline="") as handle:
        trials = list(csv.DictReader(handle))
    for row in trials:
        row["phase"] = phase_for(row)
    summary = summarize(trials, ["reader", "operation", "phase"])
    with (run_dir / "summary.csv").open("w", newline="") as target:
        writer = csv.DictWriter(
            target,
            fieldnames=list(summary[0]) if summary else ["reader", "operation", "phase", "samples"],
        )
        writer.writeheader()
        writer.writerows(summary)
    windows = summarize(trials, ["reader", "operation", "phase", "query"])
    if windows:
        with (run_dir / "windows.csv").open("w", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=list(windows[0]))
            writer.writeheader()
            writer.writerows(windows)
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
        if plan.get("cache_profile"):
            protocol_lines += [
                f"Cache profile: `{plan.get('cache_profile')}` "
                f"(configuration_arm=`{plan.get('configuration_arm')}`)",
            ]
        if plan.get("controlled_server"):
            server = plan["controlled_server"]
            protocol_lines += [
                f"Controlled server: enabled={server.get('enabled')}, "
                f"mode=`{server.get('mode')}`, latency_ms={server.get('latency_ms')}, "
                f"mbps={server.get('mbps')}",
            ]
            cache = server.get("upstream_cache") or {}
            if cache:
                protocol_lines.append(
                    f"Upstream cache: enabled={cache.get('enabled')}, "
                    f"mode=`{cache.get('mode')}`, capacity_bytes={cache.get('capacity_bytes')}, "
                    f"block_bytes={cache.get('block_bytes')}"
                )
    lines = [
        "# OpenPlanetData OSM benchmark report",
        "",
        f"Status: **{manifest['status']}**",
        "",
        f"Dataset: `{manifest['dataset'].get('resolved_url')}`",
        "",
        f"ETag: `{manifest['dataset'].get('etag')}`",
        *protocol_lines,
        "",
        "## Summary",
        "",
        "| Reader | Operation | Phase | n | p50 ms | Mean ms | p95 ms* | HTTP requests | Wire bytes | Requested bytes | Overfetch bytes | Cache hits/misses | Upstream bytes | Upstream miss/wait | Contaminated n |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for item in summary:
        requests = item["mean_http_requests"]
        wire = item["mean_network_bytes"]
        requested = item["mean_requested_bytes"]
        overfetch = item["mean_overfetch_bytes"]
        upstream_bytes = item.get("mean_server_upstream_bytes", "")
        upstream_misses = item.get("mean_server_upstream_cache_misses", "")
        upstream_waits = item.get("mean_server_upstream_cache_waits", "")
        if upstream_misses == "" and upstream_waits == "":
            miss_wait = ""
        else:
            fail_safe = upstream_misses if upstream_misses != "" else 0.0
            wait_safe = upstream_waits if upstream_waits != "" else 0.0
            miss_wait = f"{fail_safe:.2f}/{wait_safe:.2f}"
        lines.append(
            f"| {item['reader']} | {item['operation']} | {item['phase']} | "
            f"{item['samples']} | {item['p50_ms']:.3f} | {item['mean_ms']:.3f} | "
            f"{item['p95_ms_descriptive']:.3f} | "
            f"{requests if requests == '' else f'{requests:.2f}'} | "
            f"{wire if wire == '' else f'{wire:.0f}'} | "
            f"{requested if requested == '' else f'{requested:.0f}'} | "
            f"{overfetch if overfetch == '' else f'{overfetch:.0f}'} | "
            f"{item['cache_hits']}/{item['cache_misses']} | "
            f"{upstream_bytes if upstream_bytes == '' else f'{upstream_bytes:.0f}'} | "
            f"{miss_wait} | "
            f"{item.get('contaminated_samples', 0)} |"
        )
    metering_path = run_dir / "server-metering.csv"
    if metering_path.is_file():
        with metering_path.open(newline="") as handle:
            metering = list(csv.DictReader(handle))
        lines += [
            "",
            "## Controlled-server metering",
            "",
            "| Reader | GET requests | Transferred bytes | Requested bytes | Upstream bytes | Upstream requests | Cache hits/misses/waits | Request reconciliation | Byte reconciliation |",
            "|---|---:|---:|---:|---:|---:|---:|---|---|",
        ]
        for row in metering:
            lines.append(
                f"| {row['reader']} | {row['server_http_requests']} | "
                f"{row['server_transferred_bytes']} | {row['server_requested_bytes']} | "
                f"{row.get('server_upstream_bytes', '')} | "
                f"{row.get('server_upstream_requests', '')} | "
                f"{row.get('server_upstream_cache_hits', '')}/"
                f"{row.get('server_upstream_cache_misses', '')}/"
                f"{row.get('server_upstream_cache_waits', '')} | "
                f"{row['request_reconciliation']} | "
                f"{row['byte_reconciliation']} |"
            )
    fairness = manifest.get("upstream_cache_fairness")
    if fairness:
        lines += [
            "",
            "## Upstream-cache fairness",
            "",
            f"- Control: `{fairness.get('control')}`; clean: `{fairness.get('clean')}`",
            f"- Measured rows: {fairness.get('measured_rows')}; contaminated rows: "
            f"{fairness.get('contaminated_rows')} "
            f"(cold-first-pass: {fairness.get('contaminated_cold_first_pass_rows')}); "
            f"unaccounted rows: {fairness.get('unaccounted_rows')}",
            f"- Upstream origin requests/bytes: "
            f"{fairness.get('upstream_requests_total')} / "
            f"{fairness.get('upstream_bytes_total')}; "
            f"cache hits/misses/waits: {fairness.get('upstream_cache_hits_total')} / "
            f"{fairness.get('upstream_cache_misses_total')} / "
            f"{fairness.get('upstream_cache_waits_total')}",
        ]
        if not fairness.get("clean"):
            lines.append(
                "- Warning: contaminated measured rows are not clean-cache cold comparisons."
            )
    lines += (
        [
            "",
            "*Percentiles with small samples are descriptive only. p50 is the median; repeat 0 is reported separately from warm repeats.*",
            "",
            "## Limitations",
            "",
        ]
        + [f"- {value}" for value in manifest.get("limitations", [])]
        + [
            "",
            "Raw data: [trials.csv](trials.csv), [summary.csv](summary.csv), "
            "[windows.csv](windows.csv), [server-metering.csv](server-metering.csv), "
            "[manifest.json](manifest.json), [plan.json](plan.json).",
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
