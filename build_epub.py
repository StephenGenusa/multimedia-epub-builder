#!/usr/bin/env python3
"""Run the EPUB builder CLI from a source checkout: python3 build_epub.py ..."""

from epub_builder.cli import build_parser, main

__all__ = ["build_parser", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
