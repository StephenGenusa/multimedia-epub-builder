"""Run EPUBCheck, the W3C reference validator, and collect its findings.

EPUBCheck is a Java program. Its jar is installed with this project (the `epubcheck`
package on PyPI bundles it), so only Java has to be present on the machine. A different
copy can be selected with the EPUBCHECK_JAR environment variable, or by having an
`epubcheck` launcher on PATH. The built-in validator in `validator.py` checks packaging
and internal links; EPUBCheck checks full conformance to the EPUB specification.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

_ERROR_SEVERITIES = frozenset({"FATAL", "ERROR"})


@dataclass
class EpubcheckResult:
    """Findings from one EPUBCheck run."""

    version: str = ""
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _bundled_jar() -> Optional[Path]:
    """Path of the jar shipped inside the installed `epubcheck` Python package."""
    spec = importlib.util.find_spec("epubcheck")
    if spec is None or not spec.origin:
        return None
    jar = Path(spec.origin).parent / "epubcheck.jar"
    return jar if jar.is_file() else None


def _launcher_on_path() -> Optional[str]:
    """An `epubcheck` launcher on PATH, ignoring the Python package's own wrapper script.

    Installing the `epubcheck` package puts an `epubcheck` script next to the Python
    interpreter. It takes different arguments from the real tool, so it is skipped.
    """
    exe = shutil.which("epubcheck")
    if exe is None:
        return None
    if Path(exe).resolve().parent == Path(sys.executable).parent.resolve():
        return None
    return exe


def find_epubcheck() -> Optional[list[str]]:
    """Return the command that starts EPUBCheck, or None when it cannot be run.

    Order: EPUBCHECK_JAR, an `epubcheck` launcher on PATH, then the bundled jar.
    """
    jar = os.environ.get("EPUBCHECK_JAR", "").strip()
    if jar:
        if not Path(jar).is_file():
            raise RuntimeError(f"EPUBCHECK_JAR points to a file that does not exist: {jar}")
        if shutil.which("java") is None:
            raise RuntimeError("EPUBCHECK_JAR is set but 'java' was not found on PATH.")
        return ["java", "-jar", jar]
    launcher = _launcher_on_path()
    if launcher:
        return [launcher]
    bundled = _bundled_jar()
    if bundled is not None and shutil.which("java") is not None:
        return ["java", "-jar", str(bundled)]
    return None


def _format_message(msg: dict) -> str:
    text = f"{msg.get('ID', '?')}"
    locations = msg.get("locations") or []
    if locations:
        loc = locations[0]
        text += f" {loc.get('path', '')}"
        if loc.get("line", -1) not in (-1, None):
            text += f"({loc['line']},{loc.get('column', 0)})"
        if len(locations) > 1:
            text += f" (+{len(locations) - 1} more)"
    return f"{text}: {msg.get('message', '').strip()}"


def run_epubcheck(epub_path: Path, command: Optional[list[str]] = None) -> EpubcheckResult:
    """Validate `epub_path` with EPUBCheck. Raises RuntimeError if it cannot be run."""
    command = command or find_epubcheck()
    if command is None:
        raise RuntimeError(
            "EPUBCheck was requested but cannot be run: it needs Java ('java' was not found on "
            "PATH). Install a Java runtime, or set EPUBCHECK_JAR to another epubcheck.jar."
        )
    with tempfile.TemporaryDirectory(prefix="epubcheck_") as tmp:
        report_path = Path(tmp) / "report.json"
        proc = subprocess.run(
            [*command, str(epub_path), "--json", str(report_path), "--quiet"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
        if not report_path.is_file():
            detail = (proc.stderr or proc.stdout).strip().splitlines()
            raise RuntimeError(
                f"EPUBCheck did not produce a report (exit {proc.returncode})"
                + (f": {detail[-1]}" if detail else ".")
            )
        report = json.loads(report_path.read_text(encoding="utf-8"))

    result = EpubcheckResult(version=str((report.get("checker") or {}).get("checkerVersion", "")))
    for msg in report.get("messages") or []:
        severity = str(msg.get("severity", "")).upper()
        if severity in _ERROR_SEVERITIES:
            result.errors.append(_format_message(msg))
        elif severity == "WARNING":
            result.warnings.append(_format_message(msg))
    return result
