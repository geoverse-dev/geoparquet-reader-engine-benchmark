#!/usr/bin/env python3
import argparse
import tarfile
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("run_dir", type=Path)
args = parser.parse_args()
allowed = {
    "manifest.json",
    "plan.json",
    "schema.json",
    "row_groups.csv",
    "pruning.csv",
    "trials.csv",
    "validation.csv",
    "server-metering.csv",
    "windows.csv",
    "http_requests.csv",
    "resources.csv",
    "failures.csv",
    "summary.csv",
    "version_comparison.csv",
    "report.md",
    "report.html",
}
target = args.run_dir.with_suffix(".tar.gz")
with tarfile.open(target, "w:gz") as archive:
    for path in args.run_dir.rglob("*"):
        if (
            path.is_file()
            and (path.name in allowed or "logs" in path.parts)
            and path.stat().st_size <= 10 * 1024 * 1024
        ):
            archive.add(path, arcname=path.relative_to(args.run_dir.parent))
print(target)
