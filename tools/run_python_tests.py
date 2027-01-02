#!/usr/bin/env python3
"""Run the python_tests suite in several processes and verify that no test is lost.

Every worker performs the same unittest discovery and runs one slice of it, so
the import paths, loader errors and fixtures match a serial
``python -m unittest discover -s python_tests -p 'test_*.py'``.
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DISCOVER = ["discover", "-s", "python_tests", "-p", "test_*.py"]


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


class ShardLoader(unittest.TestLoader):
    def __init__(self, index, count):
        super().__init__()
        self.index = index
        self.count = count
        self.discovered = None

    def discover(self, *args, **kwargs):
        tests = list(flatten(super().discover(*args, **kwargs)))
        self.discovered = len(tests)
        # Interleaving spreads the large test classes over all workers.
        return self.suiteClass(tests[self.index::self.count])


def run_shard(index, count, report):
    sys.path[0] = str(ROOT)  # as with "python -m unittest" from the repository root
    loader = ShardLoader(index, count)
    program = unittest.main(
        module=None, argv=["python -m unittest", *DISCOVER, "--durations", "15"], testLoader=loader, exit=False
    )
    Path(report).write_text(f"{loader.discovered} {program.result.testsRun}\n", encoding="ascii")
    return 0 if program.result.wasSuccessful() else 1


def check_reports(reports, count):
    """Return an error message unless the workers ran every discovered test once."""
    totals = []
    for report in reports:
        match = re.fullmatch(r"(\d+) (\d+)\n", report)
        if not match:
            return "a worker did not report its test count"
        totals.append((int(match[1]), int(match[2])))
    discovered = {total for total, _ in totals}
    if len(totals) != count or len(discovered) != 1:
        return f"workers disagree about the discovered tests: {sorted(discovered)}"
    expected = discovered.pop()
    executed = sum(ran for _, ran in totals)
    if expected == 0 or executed != expected:
        return f"ran {executed} of {expected} discovered tests"
    return None


def run_all(count):
    with tempfile.TemporaryDirectory(prefix="pt") as scratch:
        workers = []
        for index in range(count):
            # Short names: some tests bind Unix sockets below TMPDIR.
            temporary = Path(scratch, str(index))
            temporary.mkdir()
            report = Path(scratch, f"{index}.txt")
            log = Path(scratch, f"{index}.log")
            with log.open("wb") as output:
                process = subprocess.Popen(
                    [sys.executable, __file__, "--shard", str(index), "--workers", str(count), "--report", str(report)],
                    cwd=ROOT, env={**os.environ, "TMPDIR": str(temporary)}, stdout=output, stderr=subprocess.STDOUT,
                )
            workers.append((index, process, report, log))
        failed = False
        started = time.monotonic()
        for index, process, report, log in workers:
            status = process.wait()
            failed |= status != 0
            print(f"::group::worker {index}: exit {status} after {time.monotonic() - started:.0f}s", flush=True)
            sys.stdout.buffer.write(log.read_bytes())
            print("\n::endgroup::", flush=True)
        reports = [report.read_text(encoding="ascii") if report.exists() else "" for _, _, report, _ in workers]
        error = check_reports(reports, count)
    if error:
        print(f"run_python_tests: {error}", file=sys.stderr)
    else:
        print(f"run_python_tests: all {reports[0].split()[0]} discovered tests ran in {count} workers")
    return 1 if failed or error else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workers", type=int, default=os.process_cpu_count() or 1)
    parser.add_argument("--shard", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--report", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.workers < 1:
        parser.error("--workers must be positive")
    if options.shard is not None:
        return run_shard(options.shard, options.workers, options.report)
    return run_all(options.workers)


if __name__ == "__main__":
    sys.exit(main())
