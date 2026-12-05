"""Book design: a template (layout, type, ornament), a palette (colours) and a mode.

Templates live in `templates/<name>/` as Jinja files: `book.css.j2` for the pages and
`cover_portrait.svg.j2` / `cover_landscape.svg.j2` for the generated cover, plus a
`template.yaml` describing fonts and defaults. Colours are written into the CSS and SVG
at build time, because neither rsvg-convert nor older reading systems support CSS
variables.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import jinja2
import yaml

from . import fonts
from .color import HARMONIES, contrast_ratio, derive_palette, ensure_contrast, hex_to_oklch, mix, oklch_to_hex

TEMPLATE_DIR = Path(__file__).parent / "templates"
PALETTE_FILE = Path(__file__).parent / "palettes.yaml"
VALID_MODES = ("light", "dark", "auto")
COVER_KEYS = (
    "bg0", "bg1", "glow1", "glow2", "glow3", "fg", "muted", "accent", "accent2",
    "card_fill", "line", "line_op", "emblem_fill",
)

# Themes from before templates, palettes and modes were separate options.
LEGACY_THEMES: dict[str, tuple[str, str, str]] = {
    "cinema": ("classic", "classic", "dark"),
    "full": ("classic", "classic", "light"),
    "editorial": ("classic", "editorial", "light"),
    "auto": ("classic", "classic", "auto"),
}

_SYSTEM_STACKS = {
    "sans-serif": '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif',
    "serif": 'Georgia, "Iowan Old Style", "Palatino Linotype", "Times New Roman", serif',
    "monospace": "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
}


@dataclass(frozen=True)
class FontFace:
    family: str
    weight: int = 400
    italic: bool = False

    @property
    def file_name(self) -> str:
        slug = self.family.replace(" ", "")
        return f"{slug}-{self.weight}{'i' if self.italic else ''}.ttf"


@dataclass(frozen=True)
class Template:
    name: str
    label: str
    description: str
    default_palette: str
    default_mode: str
    fonts: dict[str, dict[str, Any]]  # role (display, body, mono, cover) -> {family, weight}
    embed: tuple[FontFace, ...] = ()  # faces embedded in the EPUB (empty: reader's own fonts)
    options: dict[str, Any] = field(default_factory=dict)

    def font_stack(self, role: str) -> str:
        """CSS font-family value for a role: the bundled family, then system fallbacks."""
        spec = self.fonts.get(role) or {}
        family = spec.get("family")
        generic = spec.get("generic") or (fonts.FAMILIES[family].generic if family else "sans-serif")
        embedded = family and any(face.family == family for face in self.embed)
        return f'"{family}", {_SYSTEM_STACKS[generic]}' if embedded else _SYSTEM_STACKS[generic]


@functools.lru_cache(maxsize=None)
def load_template(name: str) -> Template:
    path = TEMPLATE_DIR / name / "template.yaml"
    if name.startswith("_") or not path.is_file():
        raise ValueError(f"Unknown template '{name}'. Choose from: {', '.join(list_templates())}.")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    template = Template(
        name=name,
        label=str(data.get("label") or name.title()),
        description=str(data.get("description") or ""),
        default_palette=str(data.get("default_palette") or "classic"),
        default_mode=str(data.get("default_mode") or "light"),
        fonts=dict(data.get("fonts") or {}),
        embed=tuple(
            FontFace(str(f["family"]), int(f.get("weight", 400)), bool(f.get("italic", False)))
            for f in data.get("embed") or []
        ),
        options=dict(data.get("options") or {}),
    )
    for spec in template.fonts.values():
        if spec.get("family") and spec["family"] not in fonts.FAMILIES:
            raise ValueError(f"Template '{name}' uses unknown font family '{spec['family']}'.")
    return template


def list_templates() -> list[str]:
    return sorted(
        p.parent.name for p in TEMPLATE_DIR.glob("*/template.yaml") if not p.parent.name.startswith("_")
    )


@functools.lru_cache(maxsize=None)
def _palette_data() -> dict[str, dict[str, Any]]:
    return yaml.safe_load(PALETTE_FILE.read_text(encoding="utf-8"))


def list_palettes() -> dict[str, str]:
    """Palette name -> one-line description."""
    return {name: str(spec.get("label") or name) for name, spec in _palette_data().items()}


def _default_cover(roles: dict[str, str], mode: str) -> dict[str, str]:
    """Cover colours for a palette that does not list its own."""
    lightness, chroma, hue = hex_to_oklch(roles["bg"])
    if mode == "dark":
        bg0 = oklch_to_hex(max(lightness - 0.035, 0.0), chroma, hue)
        bg1 = oklch_to_hex(lightness + 0.06, chroma * 1.3, hue)
    else:
        bg0 = oklch_to_hex(min(lightness, 0.975), chroma * 1.5 + 0.004, hue)
        bg1 = oklch_to_hex(lightness - 0.075, chroma * 2.5 + 0.008, hue)
    return {
        "bg0": bg0,
        "bg1": bg1,
        "glow1": roles["accent"],
        "glow2": roles["accent2"],
        "glow3": mix(roles["accent"], roles["accent2"], 0.5),
        "fg": ensure_contrast(roles["fg"], bg1, 7.0),
        "muted": ensure_contrast(roles["muted"], bg1, 4.5),
        "accent": ensure_contrast(roles["accent"], bg1, 4.5),
        "accent2": ensure_contrast(roles["accent2"], bg1, 4.5),
        "card_fill": roles["surface"],
        "line": roles["fg"],
        "line_op": "0.14",
        "emblem_fill": roles["fg"],
    }


@dataclass(frozen=True)
class Palette:
    name: str
    seed: str
    harmony: str = "analogous"
    explicit: dict[str, dict[str, Any]] = field(default_factory=dict)  # mode -> colours
    by_type: dict[str, dict[str, Any]] = field(default_factory=dict)
    options: dict[str, Any] = field(default_factory=dict)

    def colors(self, mode: str, book_type: str = "") -> dict[str, Any]:
        """Page colours for `mode` ("light" or "dark"), with cover colours under "cover"."""
        derived = derive_palette(self.seed, mode=mode, harmony=self.harmony)
        listed = dict(self.explicit.get(mode) or {})
        cover_listed = dict(listed.pop("cover", None) or {})
        roles = {**derived, **{k: str(v) for k, v in listed.items()}}
        if "on_accent" not in listed:
            white, black = contrast_ratio("#ffffff", roles["accent"]), contrast_ratio("#000000", roles["accent"])
            roles["on_accent"] = "#ffffff" if white >= black else "#000000"
        cover = {**_default_cover(roles, mode), **{k: str(v) for k, v in cover_listed.items()}}
        override = (self.by_type.get(book_type) or {}).get(mode) or {}
        cover.update({k: str(v) for k, v in (override.get("cover") or {}).items()})
        roles.update({k: str(v) for k, v in override.items() if k != "cover"})
        return {**roles, "cover": cover}


def resolve_palette(name: Optional[str], accent: Optional[str] = None, harmony: Optional[str] = None) -> Palette:
    """A named palette, or one derived from `accent` (a #rrggbb colour)."""
    if harmony is not None and harmony not in HARMONIES:
        raise ValueError(f"Unknown harmony '{harmony}'. Choose from: {', '.join(HARMONIES)}.")
    if accent:
        hex_to_oklch(accent)  # validates the colour
        return Palette(name="custom", seed=accent, harmony=harmony or "analogous")
    data = _palette_data()
    if name not in data:
        raise ValueError(f"Unknown palette '{name}'. Choose from: {', '.join(data)}.")
    spec = data[name]
    return Palette(
        name=str(name),
        seed=str(spec["seed"]),
        harmony=harmony or str(spec.get("harmony") or "analogous"),
        explicit={m: spec[m] for m in ("light", "dark") if m in spec},
        by_type=dict(spec.get("by_type") or {}),
        options=dict(spec.get("options") or {}),
    )


@dataclass(frozen=True)
class Design:
    """A fully resolved look: template + palette + mode."""

    template: Template
    palette: Palette
    mode: str

    @property
    def page_mode(self) -> str:
        """The colours pages are written in; in auto mode dark arrives through a media query."""
        return "dark" if self.mode == "dark" else "light"

    @property
    def cover_mode(self) -> str:
        """A cover is one fixed image, so auto mode uses the dark variant."""
        return "light" if self.mode == "light" else "dark"


def resolve_design(
    template: Optional[str] = None,
    palette: Optional[str] = None,
    mode: Optional[str] = None,
    accent: Optional[str] = None,
    harmony: Optional[str] = None,
    theme: Optional[str] = None,
) -> Design:
    """Combine the options into a Design. A legacy `theme` supplies defaults for the other three."""
    legacy = LEGACY_THEMES.get(theme or "")
    if theme and legacy is None:
        raise ValueError(f"Unknown theme '{theme}'. Choose from: {', '.join(LEGACY_THEMES)}.")
    tmpl = load_template(template or (legacy[0] if legacy else "classic"))
    by_legacy = legacy if legacy and tmpl.name == legacy[0] else None
    palette_name = palette or (by_legacy[1] if by_legacy else tmpl.default_palette)
    resolved_mode = mode or (by_legacy[2] if by_legacy else tmpl.default_mode)
    if resolved_mode not in VALID_MODES:
        raise ValueError(f"Unknown mode '{resolved_mode}'. Choose from: {', '.join(VALID_MODES)}.")
    return Design(template=tmpl, palette=resolve_palette(palette_name, accent, harmony), mode=resolved_mode)


def design_for(config: Any) -> Design:
    """The Design described by a BookConfig."""
    return resolve_design(
        template=config.template or None,
        palette=config.palette or None,
        mode=config.mode or None,
        accent=config.accent or None,
        harmony=config.harmony or None,
        theme=config.theme or None,
    )


# --- Rendering ---------------------------------------------------------------------------------

@functools.lru_cache(maxsize=None)
def _environment() -> jinja2.Environment:
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=lambda name: bool(name and ".svg" in name),
        undefined=jinja2.StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    env.globals.update(fit_text=fonts.fit_text, wrap_text=fonts.wrap_text, text_width=fonts.text_width, mix=mix)
    env.globals.update(rgb=_rgb_components, on_color=_on_color)
    return env


def _rgb_components(hex_color: str) -> tuple[float, float, float]:
    """#rrggbb as three 0-1 numbers, for SVG filter tables."""
    value = hex_color.lstrip("#")
    return tuple(round(int(value[i : i + 2], 16) / 255, 4) for i in (0, 2, 4))  # type: ignore[return-value]


def _on_color(hex_color: str) -> str:
    """White or black, whichever reads better on `hex_color`."""
    return "#ffffff" if contrast_ratio("#ffffff", hex_color) >= contrast_ratio("#000000", hex_color) else "#000000"


def render_template(path: str, **context: Any) -> str:
    return _environment().get_template(path).render(**context)


_RULE_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")


def _rules(css: str) -> list[tuple[str, list[str]]]:
    plain = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    return [
        (selector.strip(), [d.strip() for d in body.split(";") if d.strip()])
        for selector, body in _RULE_RE.findall(plain)
        if not selector.strip().startswith("@")
    ]


def dark_mode_overrides(light_css: str, dark_css: str) -> str:
    """Return a `prefers-color-scheme: dark` block holding only what differs in `dark_css`.

    Both stylesheets must come from the same template, so their rules line up one to one.
    """
    lines: list[str] = []
    for (selector, light), (dark_selector, dark) in zip(_rules(light_css), _rules(dark_css)):
        if selector != dark_selector:
            raise ValueError("Light and dark stylesheets do not have the same rules.")
        changed = [d for d in dark if d not in light]
        if changed:
            lines.append(f"  {selector} {{ {'; '.join(changed)}; }}")
    if not lines:
        return ""
    return "@media (prefers-color-scheme: dark) {\n" + "\n".join(lines) + "\n}\n"


def font_face_css(faces: tuple[FontFace, ...]) -> str:
    return "".join(
        f'@font-face {{ font-family: "{face.family}"; font-weight: {face.weight}; '
        f'font-style: {"italic" if face.italic else "normal"}; src: url("../fonts/{face.file_name}"); }}\n'
        for face in faces
    )


def render_css(design: Design, layout: str, in_page_nav: bool, book_type: str = "", embed_fonts: bool = True) -> str:
    """Render the book stylesheet for a design."""
    tmpl = design.template
    faces = tmpl.embed if embed_fonts else ()
    use = tmpl if embed_fonts else Template(**{**tmpl.__dict__, "embed": ()})

    def one(mode: str) -> str:
        return render_template(
            f"{tmpl.name}/book.css.j2",
            c=design.palette.colors(mode, book_type),
            mode=mode,
            layout=layout,
            in_page_nav=in_page_nav,
            stage_h=int(
                design.palette.options.get("fixed_stage_height") or tmpl.options.get("fixed_stage_height", 616)
            ) - (36 if in_page_nav else 0),
            font={role: use.font_stack(role) for role in ("display", "body", "mono")},
            template=tmpl,
        )

    css = one(design.page_mode)
    if design.mode == "auto":
        css += dark_mode_overrides(css, one("dark"))
    header = f"/* {tmpl.label} template · {design.palette.name} palette · {design.mode} mode · {layout} */\n"
    return header + font_face_css(faces) + css
