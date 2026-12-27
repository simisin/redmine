# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the strict requirements audit and surface the temporary Pillow mitigation."""

import json
import re
import subprocess
import sys
from datetime import UTC, date, datetime
from importlib.metadata import version

from install_python_wiki import BACKPORT

ADVISORY = "GHSA-rr9w-vmjp-9cg9"
CVE = "CVE-2026-137940"
EXPIRES = date(2027, 1, 15)


def mitigated(report, installed, today):
    if installed != "13.0.0" or today >= EXPIRES:
        return False
    findings = [(dep, vuln) for dep in report["dependencies"] for vuln in dep["vulns"]]
    if len(findings) != 1:
        return False
    dep, vuln = findings[0]
    return (dep["name"].lower() == "pillow" and dep["version"] == installed
            and vuln["id"] in (ADVISORY, CVE) and vuln["fix_versions"] == [])


def inventory(report):
    """Refuse partial reports and compare the actual renderer with the resolution."""
    packages = {}
    for dep in report["dependencies"]:
        name = dep["name"].lower()
        if name in packages or "skip_reason" in dep or not isinstance(dep.get("vulns"), list):
            raise ValueError("Duplicate or incomplete dependency record")
        packages[name] = dep["version"]
    # The published base stays in both vulnerability feeds. Only our local
    # build is eligible for the existing time-limited exception on that base.
    base = packages.get("pillow")
    expected = BACKPORT if base == "13.0.0" else base
    if not expected or version("Pillow") != expected:
        raise ValueError("Install the audited renderer with tools/install_python_wiki.py")
    return packages


def main():
    command = [sys.executable, "-m", "pip_audit", "--strict", "--format", "json",
               "--requirement", "requirements-python-front-controller.txt",
               "--requirement", "requirements-python-import.txt",
               "--requirement", "requirements-python-wiki.txt"]
    previous = None
    for _ in range(2):
        audit = subprocess.run(command, stdout=subprocess.PIPE)
        if audit.returncode not in (0, 1) or not audit.stdout:
            return audit.returncode or 1
        report = json.loads(audit.stdout)
        packages = inventory(report)
        if previous is not None and packages != previous:
            print("Dependency resolution changed during the audit", file=sys.stderr)
            return 1
        if audit.returncode == 0:
            # Require a stable release outside the known affected range even if the feed omits it.
            release = packages["pillow"]
            if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", release) or tuple(map(int, release.split("."))) <= (13, 0, 0):
                print("Missing Pillow advisory or unsupported release", file=sys.stderr)
                return 1
            if previous is not None or any(dep["vulns"] for dep in report["dependencies"]):
                return 1
            return 0
        for dep in report["dependencies"]:
            for vuln in dep["vulns"]:
                print(dep["name"], dep["version"], vuln["id"], "Fix versions", vuln["fix_versions"])
        if not mitigated(report, packages["pillow"], datetime.now(UTC).date()):
            return 1
        # Repeat the full policy. A blanket CVE exclusion would hide a newly available fix.
        previous = packages
    print(f"::warning::Pillow 13.0.0 is affected by {CVE}. Using {BACKPORT} and blocking ImageMath. "
          f"Update as soon as a fix is available. Mitigation expires {EXPIRES} UTC.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
