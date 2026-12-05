"""EPUBCheck integration: the W3C reference validator, run on request."""

from __future__ import annotations

import os
import shutil
import stat
import sys
from pathlib import Path

import pytest

from conftest import make_mixed_book, read_entry
from epub_builder import cli
from epub_builder.epubcheck import find_epubcheck, run_epubcheck

FAKE = '''#!{python}
import json, sys
args = sys.argv[1:]
out = args[args.index("--json") + 1]
json.dump({{
    "checker": {{"checkerVersion": "9.9.9"}},
    "messages": {messages},
}}, open(out, "w"))
sys.exit({code})
'''

ERROR_MSG = {
    "ID": "RSC-005", "severity": "ERROR", "message": "Error while parsing file: bad thing",
    "locations": [{"path": "OEBPS/pages/item_001.xhtml", "line": 12, "column": 7}],
}
WARNING_MSG = {"ID": "OPF-003", "severity": "WARNING", "message": "unused file", "locations": []}
USAGE_MSG = {"ID": "ACC-001", "severity": "USAGE", "message": "advice", "locations": []}


@pytest.fixture
def fake_epubcheck(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Install a stand-in `epubcheck` on PATH that reports the given messages."""

    def install(messages: list[dict], code: int = 0) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir(exist_ok=True)
        exe = bin_dir / "epubcheck"
        exe.write_text(FAKE.format(python=sys.executable, messages=repr(messages), code=code))
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.delenv("EPUBCHECK_JAR", raising=False)

    return install


def _text_book(tmp_path: Path) -> Path:
    src = tmp_path / "in"
    src.mkdir()
    (src / "a.md").write_text("hello\n", encoding="utf-8")
    return src


def test_messages_are_sorted_into_errors_and_warnings(tmp_path: Path, fake_epubcheck) -> None:
    fake_epubcheck([ERROR_MSG, WARNING_MSG, USAGE_MSG], code=1)
    result = run_epubcheck(tmp_path / "book.epub")
    assert result.version == "9.9.9"
    assert result.errors == [
        "RSC-005 OEBPS/pages/item_001.xhtml(12,7): Error while parsing file: bad thing"
    ]
    assert result.warnings == ["OPF-003: unused file"]


def test_jar_from_environment_is_run_with_java(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    jar = tmp_path / "epubcheck.jar"
    jar.write_bytes(b"")
    monkeypatch.setenv("EPUBCHECK_JAR", str(jar))
    assert find_epubcheck() == ["java", "-jar", str(jar)]


def test_bundled_jar_is_used_when_nothing_else_is_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EPUBCHECK_JAR", raising=False)
    command = find_epubcheck()
    assert command is not None and command[:2] == ["java", "-jar"]
    assert Path(command[2]).name == "epubcheck.jar" and Path(command[2]).is_file()


def test_pip_wrapper_script_next_to_python_is_not_mistaken_for_epubcheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`pip install epubcheck` adds an `epubcheck` script with a different command line."""
    wrapper_dir = Path(sys.executable).parent
    assert (wrapper_dir / "epubcheck").is_file()
    monkeypatch.delenv("EPUBCHECK_JAR", raising=False)
    monkeypatch.setenv("PATH", f"{wrapper_dir}{os.pathsep}{os.environ['PATH']}")
    assert find_epubcheck()[:2] == ["java", "-jar"]


def test_missing_epubcheck_is_a_clean_cli_error(
    tmp_path: Path, build, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("EPUBCHECK_JAR", raising=False)
    rc = cli.main([str(_text_book(tmp_path)), "--type", "text", "--epubcheck", "-o", str(tmp_path / "o.epub")])
    assert rc == 2
    assert "Java" in capsys.readouterr().err


def test_epubcheck_error_fails_the_build(
    tmp_path: Path, build, fake_epubcheck, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_epubcheck([ERROR_MSG], code=1)
    rc, _out = build(_text_book(tmp_path), "--type", "text", "--epubcheck")
    assert rc == 1
    assert "RSC-005" in capsys.readouterr().err


def test_epubcheck_warning_is_listed_and_build_succeeds(
    tmp_path: Path, build, fake_epubcheck, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_epubcheck([WARNING_MSG])
    rc, _out = build(_text_book(tmp_path), "--type", "text", "--epubcheck")
    out = capsys.readouterr().out
    assert rc == 0
    assert "OPF-003" in out and "EPUBCheck 9.9.9" in out


def test_epubcheck_is_not_run_unless_requested(tmp_path: Path, build, fake_epubcheck) -> None:
    fake_epubcheck([ERROR_MSG], code=1)
    rc, _out = build(_text_book(tmp_path), "--type", "text")
    assert rc == 0


def test_validate_only_with_epubcheck(tmp_path: Path, build, fake_epubcheck) -> None:
    rc, out = build(_text_book(tmp_path), "--type", "text")
    assert rc == 0
    fake_epubcheck([ERROR_MSG], code=1)
    assert cli.main(["--validate-only", str(out), "--epubcheck"]) == 1


def test_no_toc_page_does_not_link_landmarks_to_a_page_outside_the_spine(tmp_path: Path, build) -> None:
    rc, out = build(_text_book(tmp_path), "--type", "text", "--no-toc-page")
    assert rc == 0
    assert 'href="nav.xhtml"' not in read_entry(out, "OEBPS/nav.xhtml")


# --- The real validator (bundled jar; needs Java) ------------------------------------------------

REAL = find_epubcheck() if shutil.which("java") else None
MIXED = ["--type", "mixed", "--include", "mp4,mp3,png,gif,md,html", "-r"]


@pytest.mark.skipif(REAL is None, reason="Java is not installed")
@pytest.mark.parametrize(
    "args",
    [
        [*MIXED, "--target", "universal", "--series", "S", "--series-position", "2"],
        [*MIXED, "--layout", "fixed", "--theme", "auto"],
        [*MIXED, "--no-toc-page", "--toc-style", "list"],
        [*MIXED, "--animated-as-video", "--no-in-page-nav", "--theme", "editorial"],
    ],
    ids=["reflowable", "fixed", "no-toc-page", "animated-as-video"],
)
def test_generated_books_pass_the_real_epubcheck(tmp_path: Path, build, args: list[str]) -> None:
    src = make_mixed_book(tmp_path / "in")
    rc, out = build(src, *args, cover=True)
    assert rc == 0
    result = run_epubcheck(out)
    assert result.errors == [] and result.warnings == []
