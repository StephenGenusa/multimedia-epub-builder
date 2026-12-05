"""discover_book settings: a CLI argument beats book.yaml, which beats the default."""

from __future__ import annotations

from pathlib import Path

import pytest

from epub_builder.discovery import discover_book, title_from_filename

MANIFEST = """
title: Manifest Title
author: Manifest Author
subtitle: Manifest Subtitle
type: text
include: [md]
target: [android]
language: fr
theme: editorial
layout: fixed
toc_style: list
in_page_nav: false
smil: false
animated_as_video: true
generate_cover: false
include_toc_page: false
recursive: true
subjects: [One, Two]
rights: Manifest Rights
date: "2001-02-03"
publisher: Manifest Publisher
series: Manifest Series
series_position: 4
identifier: manifest-id
"""


@pytest.fixture
def book(tmp_path: Path) -> Path:
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.md").write_text("y", encoding="utf-8")
    return tmp_path


def test_defaults_without_manifest(book: Path) -> None:
    cfg = discover_book(book, book_type="text")
    assert (cfg.title, cfg.author, cfg.subtitle) == (title_from_filename(book), "", "")
    assert (cfg.targets, cfg.language, cfg.theme, cfg.layout, cfg.toc_style) == (
        ("apple",), "en", "cinema", "reflowable", "text"
    )
    assert (cfg.in_page_nav, cfg.enable_smil, cfg.animated_as_video) == (True, True, False)
    assert (cfg.generate_cover, cfg.include_toc_page) == (True, True)
    assert (cfg.subjects, cfg.rights, cfg.publisher) == ([], "", "")
    assert (cfg.collection_name, cfg.collection_position, cfg.identifier) == ("", None, "")
    assert len(cfg.date) == 10 and len(cfg.items) == 1


def test_manifest_values_are_used(book: Path) -> None:
    (book / "book.yaml").write_text(MANIFEST, encoding="utf-8")
    cfg = discover_book(book)
    assert (cfg.title, cfg.author, cfg.subtitle) == ("Manifest Title", "Manifest Author", "Manifest Subtitle")
    assert (cfg.book_type, cfg.include_extensions, cfg.targets) == ("text", (".md",), ("android",))
    assert (cfg.language, cfg.theme, cfg.layout, cfg.toc_style) == ("fr", "editorial", "fixed", "list")
    assert (cfg.in_page_nav, cfg.enable_smil, cfg.animated_as_video) == (False, False, True)
    assert (cfg.generate_cover, cfg.include_toc_page) == (False, False)
    assert cfg.subjects == ["One", "Two"]
    assert (cfg.rights, cfg.date, cfg.publisher) == ("Manifest Rights", "2001-02-03", "Manifest Publisher")
    assert (cfg.collection_name, cfg.collection_position, cfg.identifier) == ("Manifest Series", 4, "manifest-id")
    assert len(cfg.items) == 2  # recursive: true


def test_cli_arguments_override_the_manifest(book: Path) -> None:
    (book / "book.yaml").write_text(MANIFEST, encoding="utf-8")
    cfg = discover_book(
        book, title="Cli Title", author="", subtitle="Cli Sub", targets=["apple"], language="de",
        theme="full", layout="reflowable", toc_style="grid", in_page_nav=True, enable_smil=True,
        animated_as_video=False, generate_cover=True, recursive=False, subjects=["A,B", "C"],
        rights="", date="1999", publisher="Cli Pub", collection_name="Cli Series",
        collection_position=9, identifier="cli-id",
    )
    assert (cfg.title, cfg.author, cfg.subtitle) == ("Cli Title", "", "Cli Sub")
    assert (cfg.targets, cfg.language, cfg.theme, cfg.layout, cfg.toc_style) == (
        ("apple",), "de", "full", "reflowable", "grid"
    )
    assert (cfg.in_page_nav, cfg.enable_smil, cfg.animated_as_video, cfg.generate_cover) == (True, True, False, True)
    assert cfg.subjects == ["A", "B", "C"]
    assert (cfg.rights, cfg.date, cfg.publisher) == ("", "1999", "Cli Pub")
    assert (cfg.collection_name, cfg.collection_position, cfg.identifier) == ("Cli Series", 9, "cli-id")
    assert len(cfg.items) == 1


def test_no_toc_page_flag_wins_but_default_defers_to_manifest(book: Path) -> None:
    (book / "book.yaml").write_text("type: text\ninclude_toc_page: true\n", encoding="utf-8")
    assert discover_book(book, include_toc_page=False).include_toc_page is False
    assert discover_book(book, include_toc_page=True).include_toc_page is True


@pytest.mark.parametrize("key", ["theme", "layout", "toc_style"])
def test_invalid_manifest_choice_is_rejected(book: Path, key: str) -> None:
    (book / "book.yaml").write_text(f"type: text\n{key}: nonsense\n", encoding="utf-8")
    with pytest.raises(ValueError, match=f"Unknown {key} 'nonsense'"):
        discover_book(book)


def test_empty_cli_title_falls_back_to_manifest(book: Path) -> None:
    (book / "book.yaml").write_text("type: text\ntitle: From Manifest\n", encoding="utf-8")
    assert discover_book(book, title="").title == "From Manifest"
