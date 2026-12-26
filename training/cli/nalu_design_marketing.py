#!/usr/bin/env python3
"""Nalu Design, Accessibility (WCAG), Marketing & Website Build-Out Studio.

Provides deterministic local auditing (HTML semantics, accessibility, WCAG contrast math,
SEO/OpenGraph/CTA conversion checks), clean responsive light-first landing-page scaffolding,
and specialist prompts for Nalu's local coding/design/marketing assistant.
"""
from __future__ import annotations

from html.parser import HTMLParser
import html as html_lib
import json
import os
from pathlib import Path
import re
from typing import Any


def _parse_hex_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(ch * 2 for ch in cleaned)
    if len(cleaned) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", cleaned):
        raise ValueError(f"Invalid hex color: {hex_color!r} (expected #RGB or #RRGGBB)")
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    def _lin(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast_ratio(fg_hex: str, bg_hex: str) -> dict[str, Any]:
    """Compute exact WCAG 2.1 contrast ratio between foreground and background hex colors."""
    l1 = _relative_luminance(_parse_hex_rgb(fg_hex))
    l2 = _relative_luminance(_parse_hex_rgb(bg_hex))
    hi, lo = max(l1, l2), min(l1, l2)
    ratio = round((hi + 0.05) / (lo + 0.05), 2)
    return {
        "ok": True,
        "foreground": fg_hex.strip(),
        "background": bg_hex.strip(),
        "ratio": ratio,
        "wcagAA_normal": ratio >= 4.5,
        "wcagAA_large": ratio >= 3.0,
        "wcagAAA_normal": ratio >= 7.0,
        "wcagAAA_large": ratio >= 4.5,
    }


class _SiteHTMLInspector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.lang: str = ""
        self.in_head = False
        self.svg_depth = 0
        self.in_title = False
        self.title_parts: list[str] = []
        self.meta_desc: str = ""
        self.has_viewport = False
        self.og_tags: set[str] = set()
        self.has_canonical = False
        self.has_jsonld = False
        self.landmarks: set[str] = set()
        self.headings: list[int] = []
        self.img_total = 0
        self.img_missing_alt = 0
        self.cta_count = 0
        self.inline_style_count = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        amap = {k.lower(): (v or "") for k, v in attrs}
        if "style" in amap and amap["style"].strip():
            self.inline_style_count += 1
        if t == "head":
            self.in_head = True
        elif t == "svg":
            self.svg_depth += 1
        elif t == "html":
            self.lang = amap.get("lang", "").strip()
        elif t == "title":
            if self.svg_depth == 0 and (self.in_head or not self.title_parts):
                self.in_title = True
        elif t == "meta":
            name = amap.get("name", "").lower()
            prop = amap.get("property", "").lower()
            if name == "description" and amap.get("content", "").strip():
                self.meta_desc = amap["content"].strip()
            if name == "viewport":
                self.has_viewport = True
            if prop.startswith("og:") and amap.get("content", "").strip():
                self.og_tags.add(prop)
        elif t == "link":
            if "canonical" in amap.get("rel", "").lower() and amap.get("href", "").strip():
                self.has_canonical = True
        elif t == "script":
            if amap.get("type", "").lower() == "application/ld+json":
                self.has_jsonld = True
        elif t in ("header", "nav", "main", "footer", "section"):
            self.landmarks.add(t)
        elif t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.headings.append(int(t[1]))
        elif t == "img":
            self.img_total += 1
            if "alt" not in amap or not amap["alt"].strip():
                self.img_missing_alt += 1
        elif t in ("button", "a"):
            cls = amap.get("class", "").lower()
            if t == "button" or any(k in cls for k in ("cta", "btn", "button", "primary")):
                self.cta_count += 1

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self.in_title = False
        elif t == "head":
            self.in_head = False
        elif t == "svg" and self.svg_depth > 0:
            self.svg_depth -= 1

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)


def audit_site(path_str: str | Path) -> dict[str, Any]:
    """Audit a local HTML file (or directory containing index.html) for Design, UX, A11y & Marketing/SEO."""
    try:
        p = Path(path_str).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        return {"ok": False, "error": f"Could not resolve path: {exc}"}
    if p.is_dir():
        cand = p / "index.html"
        if not cand.is_file():
            htmls = sorted(p.glob("*.html"))
            cand = htmls[0] if htmls else cand
        p = cand
    if not p.is_file():
        return {"ok": False, "error": f"HTML file not found: {p}"}

    try:
        raw = p.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"ok": False, "error": f"Could not read HTML file: {exc}"}
    ins = _SiteHTMLInspector()
    ins.feed(raw)
    ins.close()
    title = " ".join("".join(ins.title_parts).split())

    checks: list[dict[str, Any]] = []

    def _add(pillar: str, name: str, passed: bool, detail: str) -> None:
        checks.append({"pillar": pillar, "check": name, "passed": passed, "detail": detail})

    # Design / UX / Accessibility checks
    _add("design-a11y", "HTML lang attribute", bool(ins.lang), f"lang={ins.lang!r}" if ins.lang else "Missing <html lang='en'>")
    _add("design-a11y", "Responsive viewport meta", ins.has_viewport, "Present" if ins.has_viewport else "Missing <meta name='viewport'>")
    has_landmarks = {"header", "main", "footer"}.issubset(ins.landmarks)
    _add("design-a11y", "Semantic landmarks (header/main/footer)", has_landmarks, f"Found: {sorted(ins.landmarks)}")
    h1_count = ins.headings.count(1)
    _add("design-a11y", "Single H1 hierarchy", h1_count == 1, f"H1 count = {h1_count} (headings: {ins.headings[:10]})")
    alt_ok = ins.img_missing_alt == 0
    _add("design-a11y", "Image alt text coverage", alt_ok, f"{ins.img_total - ins.img_missing_alt}/{ins.img_total} images have non-empty alt")
    _add("design-a11y", "Low inline-style bloat", ins.inline_style_count <= 5, f"{ins.inline_style_count} inline style attributes")

    # Marketing / SEO / Conversion checks
    title_ok = 20 <= len(title) <= 68
    _add("marketing-seo", "SEO title length (20-68 chars)", title_ok, f"{len(title)} chars: {title!r}")
    desc_ok = 60 <= len(ins.meta_desc) <= 165
    _add("marketing-seo", "Meta description length (60-165 chars)", desc_ok, f"{len(ins.meta_desc)} chars")
    og_needed = {"og:title", "og:description"}
    og_ok = og_needed.issubset(ins.og_tags)
    _add("marketing-seo", "OpenGraph social preview tags", og_ok, f"Found: {sorted(ins.og_tags)}")
    _add("marketing-seo", "Canonical URL tag", ins.has_canonical, "Present" if ins.has_canonical else "Missing <link rel='canonical'>")
    _add("marketing-seo", "Structured JSON-LD schema", ins.has_jsonld, "Present" if ins.has_jsonld else "Missing application/ld+json")
    _add("marketing-seo", "Clear conversion CTA element", ins.cta_count >= 1, f"{ins.cta_count} CTA/button elements found")

    passed_n = sum(1 for c in checks if c["passed"])
    score_pct = round(100.0 * passed_n / max(1, len(checks)), 1)
    return {
        "ok": True,
        "file": str(p),
        "scorePct": score_pct,
        "passed": passed_n,
        "total": len(checks),
        "checks": checks,
    }


def _write_nofollow(path: Path, text: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(path), flags, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def scaffold_landing_page(
    out_dir: str | Path,
    *,
    brand: str = "Nalu Studio",
    headline: str = "Build fast, clear products with craft and zero bloat.",
    subheadline: str = "A responsive, accessible, conversion-focused landing page starter with semantic HTML5, high-contrast tokens, and SEO metadata baked in.",
    cta_label: str = "Start Building",
    accent_hex: str = "#0B63CE",
    force: bool = False,
) -> dict[str, Any]:
    """Scaffold a clean, responsive, WCAG-AAA light-mode landing page starter locally."""
    # Validate & canonicalize accent_hex BEFORE creating any directories
    r, g, b = _parse_hex_rgb(accent_hex)
    e_accent = f"#{r:02X}{g:02X}{b:02X}"
    accent_contrast = contrast_ratio("#FFFFFF", e_accent)

    raw_dest = Path(out_dir).expanduser()
    if raw_dest.is_symlink():
        return {"ok": False, "error": f"Refusing to scaffold into symlink directory: {raw_dest}"}
    dest = raw_dest.resolve()
    if dest.exists() and not dest.is_dir():
        return {"ok": False, "error": f"Output path exists and is not a directory: {dest}"}

    html_target = dest / "index.html"
    css_target = dest / "styles.css"
    for fp in (html_target, css_target):
        if fp.is_symlink():
            return {"ok": False, "error": f"Refusing to overwrite symlink file: {fp}"}
        if fp.exists() and not force:
            return {"ok": False, "error": f"File already exists ({fp}); pass --force to overwrite."}

    dest.mkdir(parents=True, exist_ok=True)

    e_brand = html_lib.escape(brand, quote=True)
    e_head = html_lib.escape(headline, quote=True)
    e_sub = html_lib.escape(subheadline, quote=True)
    e_sub_meta = html_lib.escape(" ".join(subheadline.split())[:155], quote=True)
    e_cta = html_lib.escape(cta_label, quote=True)
    safe_css_brand = re.sub(r"[\r\n\x00-\x1f]+", " ", brand).replace("*/", "* /").replace("/*", "/ *")
    raw_title = f"{brand} — Modern Product & Web Experience"
    if len(raw_title) > 64:
        raw_title = (brand[:40].rstrip() + " — Web Experience") if len(brand) > 40 else raw_title[:64].rstrip()
    title_text = html_lib.escape(raw_title, quote=True)
    jsonld_text = (
        json.dumps({"@context": "https://schema.org", "@type": "Organization", "name": brand}, indent=2)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )

    css_content = f"""/* {safe_css_brand} Design Tokens & Responsive Layout (Light-First, WCAG AAA Text Contrast) */
:root {{
  --bg: #ffffff;
  --surface: #f6f8fb;
  --ink: #0f172a;
  --muted: #475569;
  --border: #e2e8f0;
  --accent: {e_accent};
  --accent-ink: #ffffff;
  --radius: 14px;
  --max-w: 1120px;
}}

* {{ box-sizing: border-box; }}
html {{ scroll-behavior: smooth; }}
body {{
  margin: 0;
  font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, sans-serif;
  background: var(--bg);
  color: var(--ink);
  line-height: 1.6;
  -webkit-font-smoothing: antialiased;
}}

.wrap {{ width: min(var(--max-w), 92vw); margin: 0 auto; }}
header {{
  border-bottom: 1px solid var(--border);
  background: rgba(255, 255, 255, 0.92);
  position: sticky;
  top: 0;
  backdrop-filter: blur(10px);
}}
.nav-row {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 1rem 0;
  gap: 1rem;
}}
.brand {{ font-weight: 800; font-size: 1.15rem; letter-spacing: -0.02em; color: var(--ink); text-decoration: none; }}
nav {{ display: flex; gap: 1.25rem; align-items: center; }}
nav a {{ color: var(--muted); text-decoration: none; font-weight: 500; }}
nav a:hover {{ color: var(--ink); }}

.btn-primary {{
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--accent);
  color: var(--accent-ink);
  padding: 0.78rem 1.35rem;
  border-radius: 999px;
  font-weight: 700;
  text-decoration: none;
  border: none;
  cursor: pointer;
}}
.btn-secondary {{
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--surface);
  color: var(--ink);
  padding: 0.78rem 1.35rem;
  border-radius: 999px;
  font-weight: 600;
  text-decoration: none;
  border: 1px solid var(--border);
}}

.hero {{ padding: clamp(3.5rem, 8vw, 6.5rem) 0 4rem; text-align: center; }}
.hero h1 {{
  font-size: clamp(2.1rem, 5vw, 3.6rem);
  line-height: 1.1;
  letter-spacing: -0.03em;
  max-width: 18ch;
  margin: 0 auto 1.25rem;
}}
.hero p {{
  font-size: 1.125rem;
  color: var(--muted);
  max-width: 56ch;
  margin: 0 auto 2rem;
}}
.cta-row {{ display: flex; justify-content: center; gap: 0.85rem; flex-wrap: wrap; }}

.grid {{
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 1.25rem;
  padding: 2rem 0 4.5rem;
}}
.card {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 1.5rem;
}}
.card h2 {{ margin: 0 0 0.5rem; font-size: 1.15rem; }}
.card p {{ margin: 0; color: var(--muted); font-size: 0.96rem; }}

footer {{
  border-top: 1px solid var(--border);
  padding: 2rem 0;
  color: var(--muted);
  font-size: 0.9rem;
}}

@media (max-width: 640px) {{
  nav a:not(.btn-primary) {{ display: none; }}
}}
"""

    html_content = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title_text}</title>
  <meta name="description" content="{e_sub_meta}">
  <link rel="canonical" href="https://example.com/">
  <meta property="og:type" content="website">
  <meta property="og:title" content="{title_text}">
  <meta property="og:description" content="{e_sub_meta}">
  <link rel="stylesheet" href="./styles.css">
  <script type="application/ld+json">
{jsonld_text}
  </script>
</head>
<body>
  <header>
    <div class="wrap nav-row">
      <a class="brand" href="#top">{e_brand}</a>
      <nav aria-label="Primary navigation">
        <a href="#features">Features</a>
        <a href="#proof">Proof</a>
        <a class="btn-primary" href="#start">{e_cta}</a>
      </nav>
    </div>
  </header>

  <main id="top">
    <section class="hero wrap">
      <h1>{e_head}</h1>
      <p>{e_sub}</p>
      <div class="cta-row" id="start">
        <a class="btn-primary" href="#features">{e_cta}</a>
        <a class="btn-secondary" href="#proof">See How It Works</a>
      </div>
    </section>

    <section class="wrap grid" id="features" aria-label="Core value propositions">
      <article class="card">
        <h2>Clear Positioning</h2>
        <p>Lead with a concrete outcome in the first 5 seconds so visitors understand the value immediately.</p>
      </article>
      <article class="card">
        <h2>Accessible Craft</h2>
        <p>Semantic landmarks, keyboard focus clarity, and WCAG-verified high-contrast typography out of the box.</p>
      </article>
      <article class="card" id="proof">
        <h2>Fast Conversion Path</h2>
        <p>Zero heavy scripts, crisp mobile breakpoints, and clean SEO/OpenGraph metadata ready for launch.</p>
      </article>
    </section>
  </main>

  <footer>
    <div class="wrap">&copy; 2026 {e_brand}. Built cleanly with semantic HTML5 &amp; CSS.</div>
  </footer>
</body>
</html>
"""

    _write_nofollow(css_target, css_content)
    _write_nofollow(html_target, html_content)
    audit = audit_site(html_target)
    return {
        "ok": True,
        "outDir": str(dest),
        "files": [str(html_target), str(css_target)],
        "ctaContrast": accent_contrast,
        "audit": audit,
    }


def build_design_prompt(task: str, file_context: str = "") -> str:
    return (
        "You are Nalu's Senior Product Designer & Frontend Architect.\n"
        "Respond with concrete, implementable UI/UX guidance:\n"
        "1. Visual hierarchy, spacing scale (4/8px), typography pairing, and light-first color tokens (WCAG AA/AAA contrast).\n"
        "2. Responsive layout structure (desktop + mobile breakpoints) and accessible semantic HTML/ARIA.\n"
        "3. Ready-to-drop clean CSS/HTML/React code blocks with zero placeholder hand-waving.\n\n"
        + (f"[Workspace Context]\n{file_context}\n\n" if file_context else "")
        + f"Design Task:\n{task}"
    )


def build_marketing_prompt(task: str, file_context: str = "") -> str:
    return (
        "You are Nalu's Growth Marketing & Conversion Copywriting Strategist.\n"
        "Deliver sharp, honest, specific marketing assets (zero empty buzzwords or fabricated claims):\n"
        "1. Ideal Customer Profile (ICP) & crisp value proposition (headline <= 10 words, subheadline <= 24 words).\n"
        "2. Above-the-fold hero copy, 3 concrete proof points, objection handling, and primary/secondary CTA copy.\n"
        "3. SEO title (<= 60 chars), meta description (<= 155 chars), OpenGraph copy, and launch distribution plan.\n\n"
        + (f"[Workspace Context]\n{file_context}\n\n" if file_context else "")
        + f"Marketing Task:\n{task}"
    )
