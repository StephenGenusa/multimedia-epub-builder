"""Built-in EPUB 3 structural, XML, SMIL, and multi-media integrity validator."""

from __future__ import annotations

import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

CONTAINER_NS = {"c": "urn:oasis:names:tc:opendocument:xmlns:container"}
OPF_NS = {
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
}
XHTML_NS = "{http://www.w3.org/1999/xhtml}"
SMIL_NS = "{http://www.w3.org/ns/SMIL}"

_URI_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")

UNCOMPRESSED_EXTS = (".mp4", ".mp3", ".m4a")


@dataclass
class ValidationReport:
    """Result of validating an EPUB 3 archive."""

    epub_path: Path
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    video_count: int = 0
    audio_count: int = 0
    image_count: int = 0
    smil_count: int = 0
    page_count: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors


def _resolve_zip_href(base_entry: str, href: str) -> str:
    clean_href = href.split("#", 1)[0].split("?", 1)[0]
    base_dir = posixpath.dirname(base_entry)
    return posixpath.normpath(posixpath.join(base_dir, clean_href))


def validate_epub(epub_path: Path, warn_gib: float = 1.5) -> ValidationReport:
    """Verify EPUB 3 packaging rules, well-formed XML/SMIL, and internal asset references."""
    report = ValidationReport(epub_path=epub_path)

    if not epub_path.is_file():
        report.errors.append(f"EPUB file does not exist: {epub_path}")
        return report

    try:
        zf = zipfile.ZipFile(epub_path, "r")
    except zipfile.BadZipFile as exc:
        report.errors.append(f"Invalid ZIP archive: {exc}")
        return report

    with zf:
        infos = zf.infolist()
        names = set(zf.namelist())
        if not infos:
            report.errors.append("Archive is empty.")
            return report

        # 1. Validate mimetype entry.
        first = infos[0]
        if first.filename != "mimetype":
            report.errors.append(f"First ZIP entry must be 'mimetype', found '{first.filename}'.")
        if first.compress_type != zipfile.ZIP_STORED:
            report.errors.append("'mimetype' must be stored uncompressed (ZIP_STORED).")
        if "mimetype" in names and zf.read("mimetype") != b"application/epub+zip":
            report.errors.append("'mimetype' content must be exact bytes 'application/epub+zip'.")

        # 2. Verify streaming media (.mp4/.mp3/.m4a) are stored uncompressed & check ZIP64/size.
        uses_zip64 = False
        for info in infos:
            if info.filename.lower().endswith(UNCOMPRESSED_EXTS) and info.compress_type != zipfile.ZIP_STORED:
                report.errors.append(
                    f"Media entry '{info.filename}' should be ZIP_STORED (uncompressed)."
                )
            if info.header_offset >= 0xFFFFFFFF or info.file_size >= 0xFFFFFFFF:
                uses_zip64 = True

        epub_size = epub_path.stat().st_size
        if uses_zip64 or epub_size >= 2 * 1024 * 1024 * 1024:
            report.warnings.append(
                f"EPUB is {epub_size / (1024 ** 3):.2f} GiB and uses ZIP64/exceeds 2 GiB: "
                "Apple Books often fails to load pages past ~2 GB; compress media "
                "(--compression balanced/compact) or split with --max-epub-mb 1500."
            )
        elif epub_size >= int(warn_gib * 1024 * 1024 * 1024):
            report.warnings.append(
                f"EPUB is {epub_size / (1024 ** 3):.2f} GiB (close to Apple Books' ~2 GB limit); "
                "if pages load slowly or go blank, try --compression balanced or --max-epub-mb 1500."
            )

        # 3. Parse META-INF/container.xml.
        if "META-INF/container.xml" not in names:
            report.errors.append("Missing META-INF/container.xml.")
            return report

        try:
            container_root = ET.fromstring(zf.read("META-INF/container.xml"))
        except ET.ParseError as exc:
            report.errors.append(f"Malformed META-INF/container.xml: {exc}")
            return report

        rootfile_el = container_root.find(".//c:rootfile", CONTAINER_NS)
        if rootfile_el is None or not rootfile_el.attrib.get("full-path"):
            report.errors.append("container.xml missing <rootfile full-path='...'>.")
            return report

        opf_entry = rootfile_el.attrib["full-path"]
        if opf_entry not in names:
            report.errors.append(f"OPF rootfile missing from archive: {opf_entry}")
            return report

        # 4. Parse OPF 3.0 package document.
        try:
            opf_root = ET.fromstring(zf.read(opf_entry))
        except ET.ParseError as exc:
            report.errors.append(f"Malformed OPF '{opf_entry}': {exc}")
            return report

        if opf_root.attrib.get("version") != "3.0":
            report.errors.append(f"Expected OPF version '3.0', found '{opf_root.attrib.get('version')}'.")

        metadata_el = opf_root.find("opf:metadata", OPF_NS)
        if metadata_el is None:
            report.errors.append("OPF missing <metadata>.")
        else:
            for req in ("dc:identifier", "dc:title", "dc:language"):
                if metadata_el.find(req, OPF_NS) is None:
                    report.errors.append(f"OPF metadata missing required <{req}>.")
            has_modified = any(
                m.attrib.get("property") == "dcterms:modified"
                for m in metadata_el.findall("opf:meta", OPF_NS)
            )
            if not has_modified:
                report.errors.append("OPF metadata missing <meta property='dcterms:modified'>.")

        manifest_items: dict[str, tuple[str, str, str]] = {}
        manifest_el = opf_root.find("opf:manifest", OPF_NS)
        if manifest_el is None:
            report.errors.append("OPF missing <manifest>.")
            return report

        has_nav = False
        for item_el in manifest_el.findall("opf:item", OPF_NS):
            item_id = item_el.attrib.get("id", "")
            href = item_el.attrib.get("href", "")
            media_type = item_el.attrib.get("media-type", "")
            props = item_el.attrib.get("properties", "")
            if "nav" in props.split():
                has_nav = True

            full_target = _resolve_zip_href(opf_entry, href)
            if full_target not in names:
                report.errors.append(f"Manifest item '{item_id}' points to missing entry '{full_target}'.")
            manifest_items[item_id] = (full_target, media_type, props)

            if media_type.startswith("video/"):
                report.video_count += 1
            elif media_type.startswith("audio/"):
                report.audio_count += 1
            elif media_type.startswith("image/") and href.startswith("images/"):
                report.image_count += 1
            elif media_type == "application/smil+xml":
                report.smil_count += 1

        if not has_nav:
            report.errors.append("OPF manifest missing an item with properties='nav'.")

        spine_el = opf_root.find("opf:spine", OPF_NS)
        if spine_el is None:
            report.errors.append("OPF missing <spine>.")
        else:
            for ref in spine_el.findall("opf:itemref", OPF_NS):
                idref = ref.attrib.get("idref", "")
                if idref not in manifest_items:
                    report.errors.append(f"Spine <itemref idref='{idref}'> not found in manifest.")
                else:
                    report.page_count += 1

        # 5. Parse all XHTML & SMIL documents and verify linked assets exist.
        for item_id, (entry_path, media_type, _props) in manifest_items.items():
            if entry_path not in names:
                continue

            if media_type == "application/xhtml+xml":
                try:
                    doc = ET.fromstring(zf.read(entry_path))
                except ET.ParseError as exc:
                    report.errors.append(f"Malformed XHTML '{entry_path}' (id={item_id}): {exc}")
                    continue

                for elem in doc.iter():
                    tag = elem.tag
                    attrs_to_check: list[str] = []
                    if tag == f"{XHTML_NS}video":
                        attrs_to_check.extend(["poster", "src"])
                    elif tag in (f"{XHTML_NS}audio", f"{XHTML_NS}source", f"{XHTML_NS}img", f"{XHTML_NS}track"):
                        attrs_to_check.append("src")
                    elif tag in (f"{XHTML_NS}link", f"{XHTML_NS}a"):
                        attrs_to_check.append("href")

                    for attr in attrs_to_check:
                        val = elem.attrib.get(attr)
                        if not val or val.startswith(("#", "//")) or _URI_SCHEME_RE.match(val):
                            continue
                        target = _resolve_zip_href(entry_path, val)
                        if target not in names:
                            report.errors.append(
                                f"Broken reference in '{entry_path}': {attr}='{val}' -> '{target}' not in EPUB."
                            )

            elif media_type == "application/smil+xml":
                try:
                    smil_doc = ET.fromstring(zf.read(entry_path))
                except ET.ParseError as exc:
                    report.errors.append(f"Malformed SMIL '{entry_path}' (id={item_id}): {exc}")
                    continue

                for elem in smil_doc.iter():
                    if elem.tag in (f"{SMIL_NS}text", f"{SMIL_NS}audio"):
                        val = elem.attrib.get("src")
                        if not val:
                            continue
                        target = _resolve_zip_href(entry_path, val)
                        if target not in names:
                            report.errors.append(
                                f"Broken SMIL reference in '{entry_path}': src='{val}' -> '{target}' not in EPUB."
                            )

    return report
