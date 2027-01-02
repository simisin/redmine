# SPDX-License-Identifier: GPL-2.0-or-later
"""Audit all Python requirements and check the installed renderer."""

import json
import subprocess
import sys
from importlib.metadata import version

from install_python_wiki import pillow_pin


def inventory(report):
    """Refuse partial reports and compare the actual renderer with the resolution."""
    packages = {}
    for dep in report["dependencies"]:
        name = dep["name"].lower()
        if name in packages or "skip_reason" in dep or not isinstance(dep.get("vulns"), list):
            raise ValueError("Duplicate or incomplete dependency record")
        packages[name] = dep["version"]
    expected = pillow_pin()
    if packages.get("pillow") != expected or version("Pillow") != expected:
        raise ValueError("Install the audited renderer with tools/install_python_wiki.py")


def main():
    command = [sys.executable, "-m", "pip_audit", "--strict", "--format", "json",
               "--requirement", "requirements-python-front-controller.txt",
               "--requirement", "requirements-python-import.txt",
               "--requirement", "requirements-python-wiki.txt"]
    audit = subprocess.run(command, stdout=subprocess.PIPE)
    if audit.returncode not in (0, 1) or not audit.stdout:
        return audit.returncode or 1
    report = json.loads(audit.stdout)
    inventory(report)
    result = audit.returncode
    for dep in report["dependencies"]:
        for vuln in dep["vulns"]:
            print(dep["name"], dep["version"], vuln["id"], "Fix versions", vuln["fix_versions"])
            result = 1
    return result


if __name__ == "__main__":
    sys.exit(main())
