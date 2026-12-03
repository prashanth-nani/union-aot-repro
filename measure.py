#!/usr/bin/env python3
"""Generates one variant at one size, publishes it with Native AOT and prints what the publish cost, as JSON.

Measured: the publish's wall time (restore excluded: it runs first, untimed), the IlcCompile and LinkNative
targets' times from MSBuild's performance summary, the largest child process's peak memory (the ILC compiler's,
as the build runs in one node with no build servers) and the native binary's size.

Usage: measure.py --variant union|oneof --count N --work DIR [--rid linux-arm64]
"""

import argparse
import json
import pathlib
import re
import resource
import shutil
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
TARGETS = ("IlcCompile", "LinkNative")


def run(command: list[str], log: pathlib.Path) -> int:
    with log.open("w") as out:
        return subprocess.run(command, stdout=out, stderr=subprocess.STDOUT, check=False).returncode


def target_seconds(log_text: str) -> dict[str, float | None]:
    # "Target Performance Summary:" lists "<ms> ms  <target>  <n> calls"; the task summary after it is not read.
    summary = log_text.split("Target Performance Summary:", 1)[-1].split("Task Performance Summary:", 1)[0]
    found: dict[str, float | None] = {name: None for name in TARGETS}
    for name in TARGETS:
        match = re.search(rf"^\s*(\d+) ms\s+{name}\s+\d+ calls", summary, re.MULTILINE)
        if match:
            found[name] = int(match.group(1)) / 1000
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--variant", choices=["union", "oneof"], required=True)
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--work", type=pathlib.Path, required=True)
    parser.add_argument("--rid", default="linux-arm64")
    args = parser.parse_args()

    app = args.work / f"{args.variant}-{args.count}"
    subprocess.run(
        [sys.executable, str(HERE / "generate.py"), "--variant", args.variant, "--count", str(args.count), "--out", str(app)],
        check=True,
    )
    shutil.copy(HERE / "global.json", app / "global.json")
    project = str(app / "Repro.csproj")
    common = ["-nodeReuse:false", "-p:UseSharedCompilation=false"]

    if run(["dotnet", "restore", project, "-r", args.rid, *common], app / "restore.log") != 0:
        sys.exit(f"restore failed; see {app / 'restore.log'}")

    publish_log = app / "publish.log"
    started = time.monotonic()
    code = run(
        [
            "dotnet", "publish", project, "-c", "Release", "-r", args.rid, "--no-restore", "-m:1", *common,
            "-o", str(app / "out"), "-clp:PerformanceSummary", "-bl:" + str(app / "publish.binlog"),
        ],
        publish_log,
    )
    seconds = time.monotonic() - started
    peak_kib = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss  # KiB on Linux
    text = publish_log.read_text(errors="replace")
    binary = app / "out" / "Repro"
    result = {
        "variant": args.variant,
        "count": args.count,
        "exit": code,
        "publish_s": round(seconds, 1),
        **{f"{name}_s": value for name, value in target_seconds(text).items()},
        "peak_rss_mib": round(peak_kib / 1024),
        "binary_bytes": binary.stat().st_size if binary.exists() else None,
        "warnings": len(re.findall(r"warning (?:IL|AOT)\d{4}", text)),
    }
    print(json.dumps(result))
    if code != 0:
        print(text[-4000:], file=sys.stderr)
        sys.exit(code)


if __name__ == "__main__":
    main()
