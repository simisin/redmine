# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the strict requirements audit and surface the temporary Pillow mitigation."""

import json
import subprocess
import sys
from datetime import UTC, date, datetime
from importlib.metadata import version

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


def main():
    command = [sys.executable, "-m", "pip_audit", "--strict",
               "--requirement", "requirements-python-front-controller.txt",
               "--requirement", "requirements-python-wiki.txt"]
    audit = subprocess.run([*command, "--format", "json"], stdout=subprocess.PIPE)
    if audit.returncode == 0:
        return 0
    if audit.returncode != 1 or not audit.stdout:
        return audit.returncode
    report = json.loads(audit.stdout)
    for dep in report["dependencies"]:
        for vuln in dep["vulns"]:
            print(dep["name"], dep["version"], vuln["id"], "Fix versions", vuln["fix_versions"])
    if not mitigated(report, version("Pillow"), datetime.now(UTC).date()):
        return 1
    print(f"::warning::Pillow 13.0.0 still contains {CVE}. Both isolated renderers block ImageMath. "
          f"Update as soon as a fix is available. Mitigation expires {EXPIRES} UTC.", flush=True)
    return subprocess.run([*command, "--ignore-vuln", CVE]).returncode


if __name__ == "__main__":
    sys.exit(main())
