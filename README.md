# EPUB 3 Multi-Media Ebook Builder

An offline CLI pipeline and Python library that packages directories of **videos, audio/audiobooks, images/animated GIFs, Markdown/text, HTML5 chapters, or mixed media** into valid **EPUB 3** ebooks—with explicit format opt-in (`--type` / `--include`), device-targeted automatic conversion (`--target apple|android|universal`), six built-in design templates with OKLCH color palettes and embedded font subsets, generated or photo covers, visual thumbnail Tables of Contents, EPUB 3 Media Overlays (SMIL) for audiobooks, subtitles, subfolder sections, About/Contact pages, automatic multi-volume series splitting, and optional validation with EPUBCheck.

![Cover previews of the six built-in templates: classic, noir, monograph, swiss, gallery, and blueprint](docs/templates.png)

---

## Prerequisites

- **[uv](https://docs.astral.sh/uv/)** and **Python 3.10+** — every Python dependency is declared in `pyproject.toml` and installed into one project `.venv` by `uv sync`
- **`ffmpeg` & `ffprobe`** — required for video, audio, raster image conversion, subtitle `.srt` → `.vtt`, and thumbnails
- **`rsvg-convert`** (`librsvg`) — required for automatic cover PNG generation (`--generated-cover`, on by default), `--preview-designs`, and SVG TOC thumbnails
- **ImageMagick (`convert` or `magick`)** — optional; only required when converting **animated WebP** files to looping MP4
- **Java** — optional; only required for `--epubcheck` (the EPUBCheck jar itself is installed by `uv sync`)

System tools can be installed with your package manager:

```bash
# macOS (Homebrew)
brew install ffmpeg librsvg

# Ubuntu / Debian
sudo apt install ffmpeg librsvg2-bin

# Fedora
sudo dnf install ffmpeg librsvg2-tools
```

## Install

```bash
git clone https://github.com/StephenGenusa/multimedia-epub-builder.git
cd multimedia-epub-builder
uv sync                     # creates .venv with the package, its dependencies, and pytest
uv run build-epub --help    # run the CLI inside that environment
uv run pytest               # run the test suite
```

`uv.lock` pins exact versions of PyYAML, `markdown-it-py` (with linkify), Jinja2, `fonttools`, the `epubcheck` package (which bundles the EPUBCheck jar), and `pytest` in the `dev` group. `uv run python -m epub_builder` and `uv run python build_epub.py` start the same CLI, or activate the environment with `source .venv/bin/activate` to call `build-epub` directly.

---

## Quickstart

```bash
# Video ebook (default: --type video = .mp4 only, --target apple, dark classic template)
uv run build-epub ./videos -o book.epub

# Audiobook (MP3/M4A/WAV) targeting Apple Books & Android with SMIL continuous playback
uv run build-epub ./chapters --type audio --include mp3,m4a,wav --target apple,android -o audiobook.epub

# Image & animated GIF book for Apple Books (preserves animated GIFs, enforces 5.6 MP cap)
uv run build-epub ./art --type image --include jpg,png,gif,webp --target apple -o gallery.epub

# Text / Markdown / HTML book (normalizes HTML5 -> XHTML5 & bundles local <img> assets)
uv run build-epub ./docs --type text --include md,txt,html --target universal -o guide.epub

# Mixed multimedia ebook (explicit inclusion only)
uv run build-epub ./media --type mixed --include mp4,mp3,jpg,gif,md,html --target universal -o edition.epub

# Auto-split a large collection into EPUB 3 series volumes of about 1500 MB
uv run build-epub ./videos -o series.epub --max-epub-mb 1500 --recursive --mode auto
```

---

## Explicit Media Inclusion (`--type` & `--include`)

Files are discovered **only by explicit selection**—extra files in a folder are never picked up silently:

| `--type` | Default `--include` | Default TOC | Generated Cover Style |
| :--- | :--- | :---: | :--- |
| `video` *(default)* | `.mp4` | `grid` | Cinema aperture (`VIDEO EDITION`) |
| `audio` | `.mp3`, `.m4a` | `list` | Studio waveform (`AUDIOBOOK`) |
| `image` | `.jpg`, `.jpeg`, `.png`, `.gif` | `grid` | Gallery plate (`VISUAL EDITION`) |
| `text` | `.md`, `.txt` | `text` | Editorial monograph (`DIGITAL EDITION`) |
| `mixed` | *(requires `--include`)* | `grid` | Composite media (`MULTIMEDIA EDITION`) |

Use `--include` (comma-separated or repeatable) to opt into any combination of extensions or category aliases:
- **Extensions:** `mp4`, `mov`, `mkv`, `webm`, `m4v`, `mp3`, `m4a`, `wav`, `flac`, `ogg`, `opus`, `aac`, `jpg`, `jpeg`, `png`, `gif`, `svg`, `webp`, `bmp`, `tiff`, `tif`, `md`, `txt`, `html`, `htm`, `xhtml`
- **Category aliases:** `video`, `audio`, `image`, `text`, `html`

---

## Device Target Profiles (`--target`)

Specify `--target apple` *(default)*, `--target android`, or `--target universal` (equivalent to `--target apple,android`). Files already compatible with all selected targets pass through untouched when `--compression none`; incompatible files are **automatically converted**:

| Media Kind | `--target apple` (Apple Books) | `--target android` (PocketBook / Readium / Play Books) | `--target universal` (`apple,android`) |
| :--- | :--- | :--- | :--- |
| **Video** | H.264 (`yuv420p`) + AAC `.mp4`. Auto-converts `AV1`/`HEVC`/`MOV`/`MKV`/`WebM`. | H.264 (`yuv420p`) + AAC `.mp4`. | H.264 (`yuv420p`) + AAC `.mp4`. |
| **Audio** | `.mp3` / `.m4a`. Converts `wav`/`flac`/`ogg`/`opus` → `.m4a` (AAC). | `.mp3` / `.m4a`. Converts `wav`/`flac`/`ogg`/`opus` → `.mp3`. | `.mp3` / `.m4a`. Converts lossless/ogg → `.mp3`. |
| **Static Images** | `jpg`, `png`, `gif`, `svg`, static `webp`. Enforces **≤ 5.6 MP**. Converts `bmp`/`tiff`. | `jpg`, `png`, `gif`, `svg`. Converts `webp`/`bmp`/`tiff` → `jpg`/`png`. Enforces **≤ 3200px** max edge. | `jpg`, `png`, `gif`, `svg`. Converts `webp`/`bmp`/`tiff`. Enforces **≤ 3200px** edge & **≤ 5.6 MP**. |
| **Animated GIF / PNG** | Preserved intact as animated `.gif` or `.png` (resized only if > 5.6 MP; never split into frames). | Preserved intact, or looping H.264 `.mp4` with `--animated-as-video`. | Preserved intact, or looping H.264 `.mp4` with `--animated-as-video`. |
| **Animated WebP** | Auto-converted cleanly to looping H.264 `.mp4` (never split into frames). | Auto-converted cleanly to looping H.264 `.mp4`. | Auto-converted cleanly to looping H.264 `.mp4`. |
| **HTML Chapters** | Normalized HTML5 → strictly valid XHTML5 (`<script>`/`<style>` stripped); local `<img src>` assets auto-converted and bundled offline. | Same. | Same. |

HDR video (HDR10, Dolby Vision, HLG) is tone-mapped to SDR BT.709 when it is converted, so it does not look washed out; this needs an `ffmpeg` build with the `zscale` and `tonemap` filters, and the build warns if they are missing.

Files the builder re-encodes are written with `+faststart` and 44.1 kHz audio. Files that are already compatible pass through byte-for-byte, so they keep whatever sample rate and atom layout they had. A custom `--cover` and audio companion artwork are converted and downscaled to the same image limits.

---

## Compression Presets (`--compression`)

| Preset | Video | Audio | Static Images |
| :--- | :--- | :--- | :--- |
| `none` *(default)* | Pass-through (auto-converts incompatible) | Pass-through (auto-converts incompatible) | Pass-through (auto-converts / caps oversized) |
| `high` | CRF 20, max 1080p | 192k stereo | Quality 2, max 2400px |
| `balanced` | CRF 23, max 1080p | 128k stereo | Quality 4, max 1920px |
| `compact` | CRF 27, max 720p | 96k stereo | Quality 6, max 1440px |
| `tiny` | CRF 30, max 540p | 64k mono | Quality 8, max 1080px |

Safeguards: never upscales smaller videos/images, rounds odd video dimensions for `yuv420p`, keeps already target-compatible originals if a re-encode ends up larger (unless `--force-reencode`), and caches all processed media in `.epub_cache/`.

---

## Design: Templates, Palettes & Modes

The look of a book is three independent choices:

| Option | What it sets | Values |
| :--- | :--- | :--- |
| `--template` | Layout, typography, ornament, and cover style | `classic` *(default)*, `noir`, `monograph`, `swiss`, `gallery`, `blueprint` |
| `--palette` | The color set | `classic`, `editorial`, `ocean`, `ember`, `forest`, `plum`, `rose`, `gold`, `teal`, `slate` (default: the template's own) |
| `--mode` | Light or dark pages | `light`, `dark`, `auto` (light pages that follow the reader's dark setting) |

Any template works with any palette in any mode, for every book type and both layouts.

| Template | Character | Fonts | Default |
| :--- | :--- | :--- | :--- |
| `classic` | The original look: framed cover with artwork per book type | Reader's fonts; Lato on the cover | `classic`, dark |
| `noir` | Cinematic: condensed capitals, letterbox bars, a spotlight | Oswald, Inter | `gold`, dark |
| `monograph` | Literary: Garamond, justified and indented text, a centered framed cover | EB Garamond | `editorial`, light |
| `swiss` | Modernist: strict grid, heavy headings, flat color blocks | Inter | `ember`, light |
| `gallery` | Museum catalog: white space, light type, hairline frames | Jost | `slate`, light |
| `blueprint` | Technical: monospaced headings, drawing grid, title block | JetBrains Mono, Inter | `ocean`, dark |

```bash
uv run build-epub --list-designs                                   # list templates and palettes
uv run build-epub ./videos --template noir                         # a template with its defaults
uv run build-epub ./docs --type text --template monograph --palette forest --mode auto
uv run build-epub ./art --type image --template gallery --accent "#7c3aed" --harmony complementary
uv run build-epub --preview-designs sheet.png --type image --palette teal   # cover contact sheet
```

**Color.** Palettes are built in OKLCH, a perceptually uniform color space, and written out as sRGB hex. A derived palette starts from one seed color: the second accent is the seed rotated around the hue wheel (`--harmony mono`, `analogous`, `triadic`, `split`, or `complementary`), and backgrounds and grays carry a trace of the seed hue so they sit naturally with the accents. Text and accent colors are then adjusted until they meet WCAG contrast (7:1 for body text, 4.5:1 for secondary text and links) on both the page and its raised surfaces; the test suite checks every palette in both modes. `--accent "#rrggbb"` derives a palette from any color of yours. Palettes are defined in `epub_builder/palettes.yaml`.

**Fonts.** The fonts are bundled (all under the SIL Open Font License, in `epub_builder/fonts/`). Covers are rendered with them, and titles are fitted using real glyph widths. Inside the book, the template's fonts are embedded as static subsets holding only the characters the book uses—11–45 KB each for ordinary English text. `--no-embed-fonts` leaves them out and uses the reader's own fonts.

**Photo covers.** `--photo-cover` replaces the cover artwork with a picture: `--cover-photo FILE` if given, otherwise the first item's image or video poster. It is off by default. Noir, Swiss, and Blueprint tint the picture to the palette; Classic, Monograph, and Gallery show it in its own colors. (`--cover FILE` is different: it supplies a finished cover and bypasses the template.)

**Older `--theme` option.** `--theme` still works as shorthand for the classic template: `cinema` = classic palette, dark; `full` = classic palette, light; `editorial` = editorial palette, light; `auto` = classic palette, auto. `--template`, `--palette`, and `--mode` override it.

**Adding a template.** A template is a folder in `epub_builder/templates/` with `template.yaml` (fonts and defaults), `book.css.j2` (includes the shared base stylesheet, then its own rules), and `cover_portrait.svg.j2` / `cover_landscape.svg.j2`. Colors are written into the CSS and SVG at build time from the palette.

---

## Text, Markdown & HTML Chapters

- **Markdown** (`.md`, and `.txt`, which is read as Markdown) is rendered as CommonMark with tables, `~~strikethrough~~`, and automatic links for bare URLs. Raw HTML inside Markdown goes through the same clean-up as HTML chapters.
- **Local images** (`![alt](pic.png)` or `<img src="pic.png">`) are converted for the target and bundled, provided the file is an image inside the book folder. Remote images, missing files, and files outside the book folder are removed and listed under *Warnings*, because an EPUB has to work offline.
- **Links** keep `http:`, `https:`, `mailto:`, `tel:`, and `#fragment` targets. A link to another local file (for example `other.html`) loses its `href` and keeps its text, since the target is not a page in the EPUB.
- **HTML clean-up:** scripts, styles, iframes, inline SVG/MathML, inline `style`, `srcset`, and event-handler attributes are dropped; omitted `</p>`, `</li>`, and `</td>` end tags are closed.
- **Titles:** an HTML `<title>` or an audio file's title tag replaces a title that was derived from the filename, but never one set in `book.yaml`. Filename titles drop a leading number and a downloader's trailing video ID (`Title [dQw4w9WgXcQ].mp4`, `Some title_N09C6oUQX5M.mp4`) and keep mixed-case words such as `LLMs` or `iPhone`.
- **Fixed layout:** a fixed page cannot scroll, so long chapters, About/Contact pages, audio transcripts, and long captions continue on extra pages (`item_001_p02.xhtml`, …). Page breaks are estimated from text length, so pages may end a little short.

---

## Sidecar & Folder Conventions

- **Companion notes / transcripts:** `<stem>.md` or `<stem>.txt` next to a video, audio, or image file attaches as its caption/transcript (rather than duplicating a separate text chapter).
- **Video subtitles:** `<stem>.vtt`, `<stem>.srt`, or language-tagged `<stem>.en.srt` / `<stem>.es.vtt` next to a video are auto-converted (`.srt` → WebVTT) and embedded as `<track kind="subtitles" />`.
- **Audio artwork:** Embedded ID3/MP4 cover art is extracted automatically; otherwise `<stem>.jpg` or `<stem>.png` next to an audio file is used as track artwork.
- **Front / back matter:** `about.md` (`about.txt`, `bio.md`) and `contact.md` (`contact.txt`) in `input_dir` are auto-detected (or pass `--about` / `--contact`).
- **Subfolder sections:** With `-r` / `--recursive`, each subdirectory becomes a named section with nested TOC entries and section divider pages.

---

## Complete CLI Reference

### Core & Mode Selection
| Flag | Default | Description |
| :--- | :--- | :--- |
| `input_dir` | *(required)* | Directory containing media files (and optional `book.yaml` / sidecars) |
| `-o`, `--output` | `book.epub` | Output `.epub` path (multi-volume splits write `<stem>_vol1.epub`, …) |
| `--validate-only EPUB` | — | Validate an existing `.epub` archive (structure, XML, SMIL, links) and exit |
| `--epubcheck` | off | Also validate with EPUBCheck (see *Validating & Testing*); works with `--validate-only` too |
| `--type` | `video` | `video`, `audio`, `image`, `text`, or `mixed` |
| `--include` | *(from `--type`)* | Explicit extensions or category aliases (comma-separated or repeatable) |
| `--target` | `apple` | `apple`, `android`, or `universal` (comma-separated or repeatable) |
| `--smil` / `--no-smil` | `--smil` | Generate EPUB 3 Media Overlays (`.smil`) for audio chapters |
| `--animated-as-video` / `--no-animated-as-video` | off | Convert animated GIFs and APNGs to looping H.264 `.mp4` videos |

### Discovery, Appearance & Navigation
| Flag | Default | Description |
| :--- | :--- | :--- |
| `-c`, `--config` | auto | Path to YAML manifest (auto-detects `book.yaml`/`book.yml` or legacy `portfolio.yaml`) |
| `-r`, `--recursive`, `--include-subdirs` | off | Include subdirectories as named sections with nested TOC and dividers |
| `--about FILE` / `--contact FILE` | auto | Markdown/text files for front-matter About and back-matter Contact pages |
| `--max-epub-mb N` | `0` (off) | Split into EPUB 3 volumes tagged as one series, capped near `N` MB (e.g., `1500`). Items are never split: one larger than the cap gets its own volume and a warning |
| `--template` | `classic` | Book design; see *Design: Templates, Palettes & Modes* |
| `--palette` | *(from template)* | Color set |
| `--accent "#RRGGBB"` / `--harmony` | — | Derive a custom palette from one color |
| `--mode` | *(from template)* | `light`, `dark`, or `auto` |
| `--embed-fonts` / `--no-embed-fonts` | on | Embed the template's fonts as subsets |
| `--photo-cover` / `--cover-photo FILE` | off | Put a picture on the generated cover |
| `--list-designs` | — | List templates and palettes and exit |
| `--preview-designs PNG` | — | Write a contact sheet of every template's cover and exit |
| `--theme` | `cinema` | Older shorthand for the classic template: `cinema`, `full`, `editorial`, `auto` |
| `--layout` | `reflowable` | `reflowable` (Apple Books–safe block CSS) or `fixed` (1280×720 16:9 sheets) |
| `--toc-style` | *(from `--type`)* | `grid` (2-column thumbnails), `list` (thumbnail rows), or `text` |
| `--no-toc-page` | off | Omit visible Contents page from spine (reader TOC sidebar still works) |
| `--in-page-nav` / `--no-in-page-nav` | on | Show `← Previous · Contents · Next →` navigation bar on chapter pages |
| `--cover FILE` | — | Custom cover image (`.jpg`, `.png`, `.webp`) |
| `--generated-cover` / `--no-generated-cover` | on | Auto-render high-res cover PNG (`1200×1600` portrait / `1280×720` fixed) |

### Library Metadata
| Flag | Default | Description |
| :--- | :--- | :--- |
| `--title` | folder name | Book title (`dc:title`) |
| `--author` | — | Author / creator (`dc:creator`) |
| `--subtitle` | — | Subtitle (`dc:description` and cover subtitle) |
| `--language` | `en` | BCP-47 language tag (`dc:language`) |
| `--subject` | — | Subject/category tags (`dc:subject`, repeatable or comma-separated) |
| `--rights` | — | Copyright / rights notice (`dc:rights`) |
| `--date` | today | Publication date or year (`dc:date`) |
| `--publisher` | — | Publisher / studio name (`dc:publisher`) |
| `--identifier` | derived | `dc:identifier`, e.g. `urn:isbn:…`. By default a UUID derived from title, author, and language, so rebuilding a book replaces it in a reader library instead of adding a copy |
| `--series` / `--series-position` | — | EPUB 3 `belongs-to-collection` & `group-position` series metadata (split volumes count up from the position) |

### Compression & Cache
| Flag | Default | Description |
| :--- | :--- | :--- |
| `--compression` | `none` | `none`, `high`, `balanced`, `compact`, or `tiny` |
| `--crf N` | *(from preset)* | Override H.264 CRF quality (`0–51`; lower = higher quality) |
| `--max-height PX` | *(from preset)* | Cap video vertical resolution without upscaling |
| `--fps N` | — | Optional video framerate cap |
| `--audio-bitrate RATE` | *(from preset)* | Override audio bitrate (e.g., `192k`, `128k`, `96k`, `64k`) |
| `--min-size-mb N` | `0` | Only compress target-compatible files `>= N` MB |
| `--force-reencode` | off | Always use transcoded output even if the original is smaller |
| `--cache-dir DIR` / `--no-cache` | `.epub_cache` | Cache directory for processed media, thumbnails, subtitles, and covers |
| `--cache-max-age-days DAYS` | `30` | After a successful build, delete cache files no build has used for this long (`0` keeps everything). Only files in the cache's own sub-folders are touched |
| `--clear-cache` | off | Empty the cache before building |

---

## Optional `book.yaml` Manifest

Place a `book.yaml` in your input folder (or pass `-c path/to/book.yaml`):

```yaml
title: "Field Notes & Recordings"
author: "Alex Rivera"
subtitle: "Essays, audio commentary, and visual loops"
type: "mixed"
include: ["mp4", "mp3", "gif", "md", "html"]
target: ["apple", "android"]
template: "monograph"        # or the older shorthand, theme: "auto"
palette: "forest"            # or accent: "#2f7d4f" with an optional harmony
mode: "auto"
photo_cover: false
embed_fonts: true
toc_style: "grid"
recursive: true
smil: true
subjects: ["Design", "Audio", "Essays"]
rights: "© 2026 Alex Rivera. All rights reserved."
publisher: "Field Press"
identifier: "urn:uuid:1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed"   # optional; derived when omitted
date: "2026-05-01"
about: "about.md"
contact:
  heading: "Get in Touch"
  email: "hello@example.com"
  website: "https://example.com"
  links:
    - label: "GitHub"
      url: "https://github.com/example"

items:
  - file: "01_intro.md"
    title: "Introduction"
  - file: "02_commentary.mp3"
    title: "Audio Walkthrough"
    description: "Recorded studio notes."
  - file: "03_demo.mp4"
    title: "Interactive Demo"
    poster_time: 2.5
```

---

## Validating & Testing

Every build is checked by a built-in validator (ZIP packaging, well-formed XML and SMIL, internal links). It is a fast structural check, not a conformance test.

For full conformance, add `--epubcheck` to run [EPUBCheck](https://www.w3.org/publishing/epubcheck/), the W3C reference validator. Its jar is installed by `uv sync`, so the only extra requirement is Java:

```bash
uv run build-epub ./videos -o book.epub --epubcheck
uv run build-epub --validate-only book.epub --epubcheck
```

To use a different copy, set `EPUBCHECK_JAR=/path/to/epubcheck.jar` or put an `epubcheck` launcher on `PATH`; either takes precedence over the bundled jar.

EPUBCheck errors fail the build (exit code 1); its warnings are listed. Exit code 2 means a usage or input error, reported as a one-line `error: …`.

```bash
uv run pytest        # full suite (needs ffmpeg and rsvg-convert)
```

Tests that run the real EPUBCheck are skipped when Java is not installed.

---

## Using It as a Library

```python
from pathlib import Path
from epub_builder import (
    CompressionSettings, build_epub, discover_book,
    process_media_item, resolve_target_profile, validate_epub,
)

config = discover_book(Path("media"), book_type="video", title="My Reel")
target = resolve_target_profile(list(config.targets))
settings = CompressionSettings.resolve(preset="balanced")
for item in config.items:
    process_media_item(item, settings, target, Path(".epub_cache"))
report = validate_epub(build_epub(config, Path("book.epub")))
assert report.ok, report.errors
```

---

## License

This project is licensed under the [MIT License](LICENSE).

Bundled typefaces in `epub_builder/fonts/` (EB Garamond, Inter, JetBrains Mono, Jost, Lato, and Oswald) are distributed under the SIL Open Font License 1.1; see the individual `*-OFL.txt` files alongside them.
