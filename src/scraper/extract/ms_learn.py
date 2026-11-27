"""Extractor for Microsoft Learn Copilot docs. See docs/ms-learn-extractor-plan.md.

No `.md` twin exists here — the fetcher archives plain HTML from learn.microsoft.com.
Unlike Docusaurus's `.theme-doc-markdown`, there is no single clean selector for "this is
the content": the body sits in `div.content` inside `<main id="main">`, but there are
usually **two** top-level ones — the first wraps only the `<h1>`, the second is the real
body — and a handful of FAQ pages nest a `div.content` per Q&A answer *inside* the body
div, which silently doubles every answer if matched without filtering to top-level first.

Two shared `html.py` functions don't fit this site's shape and get local twins here
rather than edits there: `code_language` assumes Docusaurus's `language-` class prefix
(MS Learn uses `lang-X`, including `lang-C#`), and `promote_admonitions` assumes
Docusaurus's admonition boxes (MS Learn's are `<div class="NOTE">` etc., with the label
as the literal text of the first child `<p>`). Editing `html.py` would bump the
`docusaurus`/`nextjs_article` fingerprints and re-extract Databricks/Anthropic-cookbook
for a shape that only applies here — the same isolation `snowflake_md.py` follows.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from ..category import category_for
from .base import Extracted, RawPayload, collapse_blank_lines, parse_date, with_title_heading
from .html import (
    STRIP_SELECTORS,
    DocsConverter,
    absolutise_urls,
    code_text,
    first_text,
    meta_content,
    soupify,
    strip_chrome,
)

NAME = "ms_learn"
VERSION = "2"   # v2: microsoft-365/copilot's 118 flat pages join the docset catch-all too

MS_STRIP = STRIP_SELECTORS + (
    "#article-header", "#action-panel", "#article-metadata",
    "#ms--additional-resources-mobile", "#article-metadata-footer",
    "#ms--inline-notifications", "#site-user-feedback-footer",
    "[role='tablist']", "[hidden]",
)

# MS Learn's fence-language prefix is `lang-`, not Docusaurus's `language-`, and the
# language token itself can contain `#`/`.` (`lang-C#`) — html.py's `_LANG_CLASS` is
# `language-` only and its charset excludes both characters.
_LANG_CLASS = re.compile(r"(?:^|\s)lang-([\w#.+-]+)")
_EMPTY_LANGS = frozenset({"text", "none", "plaintext", "plain", "txt", "output", "console"})

# This module's own re-derivation of `code_languages` from the rendered fence line, so
# it needs the same widened charset — otherwise `lang-C#` would come back as `"C"`.
_FENCE_LANG = re.compile(r"^```([\w#.+-]+)", re.MULTILINE)

_ADMONITION_CLASSES = ("NOTE", "TIP", "WARNING", "IMPORTANT", "CAUTION")

# Three of the four docsets are partly or wholly flat: with no subdirectory to group
# under, plain `category_for` gives every such page its own one-off category (332/561
# microsoft-copilot-studio pages, all 112 microsoft-sales-copilot pages, 118/763
# microsoft-365/copilot pages — measured 2026-09-23; the last of these was missed by the
# initial characterization, which called the docset "mostly organized into real
# subdirectories" without checking the singleton-category rate that the corpus
# validator's `category_distribution` check caught after the first full extraction).
# Pages under one of the *named* real subdirectories keep their ordinary per-directory
# category; every other page collapses onto the docset's own name as a single catch-all
# bucket. `copilot` has real subdirectory structure throughout (only 10/237 pages flat,
# and its two real categories already cover 93% of it) and is untouched.
_FLAT_DOCSETS: dict[str, tuple[str, frozenset[str]]] = {
    "/en-us/microsoft-copilot-studio/": (
        "microsoft-copilot-studio",
        frozenset({"agents-experience", "workflows-experience", "guidance"}),
    ),
    "/en-us/microsoft-sales-copilot/": ("microsoft-sales-copilot", frozenset()),
    "/en-us/microsoft-365/copilot/": (
        "microsoft-365-copilot",
        frozenset({
            "extensibility", "connectors", "employee-self-service", "cowork",
            "agent-essentials", "responsible-ai", "pay-as-you-go", "copilot-controls",
        }),
    ),
}


class MsLearnConverter(DocsConverter):
    """DocsConverter with MS Learn's `lang-X` fence language instead of `language-X`."""

    def convert_pre(self, el, text, parent_tags):
        code = code_text(el)
        if not code.strip():
            return ""
        lang = _ms_code_language(el)
        fence = "```"
        while fence in code:                  # copied from html.DocsConverter.convert_pre —
            fence += "`"                       # only the language lookup differs
        return f"\n\n{fence}{lang}\n{code.rstrip()}\n{fence}\n\n"


def _to_markdown(node: Tag) -> str:
    """`html.to_markdown()` hardcodes `DocsConverter`; this site needs `MsLearnConverter`."""
    return MsLearnConverter(
        heading_style="ATX",
        bullets="-",
        escape_underscores=False,
        escape_asterisks=False,
    ).convert_soup(node)


def _ms_code_language(pre: Tag) -> str:
    """A local twin of `html.code_language` for MS Learn's `lang-X` classes."""
    for element in (pre, pre.find("code")):
        if element is None:
            continue
        match = _LANG_CLASS.search(" ".join(element.get("class") or []))
        if match:
            lang = match.group(1)
            return "" if lang.lower() in _EMPTY_LANGS else lang
    return ""


def _promote_ms_admonitions(root: Tag) -> None:
    """`<div class="NOTE">/<TIP>/...` → the house blockquote admonition.

    A local twin of `html.promote_admonitions` (Docusaurus-shaped: `.theme-admonition`
    selector, label from an `admonitionHeading` div or a class-name regex) — MS Learn's
    label is the literal, already-capitalised text of the first child `<p>` ("Note",
    "Tip", ...), not a heading div or a regex on the class name (which is uppercase and
    is not itself the label: "NOTE" the class vs "Note" the text).
    """
    selector = ", ".join(f"div.{cls}" for cls in _ADMONITION_CLASSES)
    for box in root.select(selector):
        label_el = box.find("p")
        if label_el is not None:
            label = label_el.get_text(" ", strip=True) or "Note"
            label_el.decompose()
        else:
            label = "Note"
        quote = BeautifulSoup("<blockquote></blockquote>", "html.parser").blockquote
        quote.append(BeautifulSoup(f"<p><strong>{label}:</strong></p>", "html.parser").p)
        for child in list(box.children):
            quote.append(child.extract() if isinstance(child, Tag) else child)
        box.replace_with(quote)


def _select_content(main: Tag) -> Tag:
    """Pick the body div among MS Learn's `div.content` matches inside `<main>`.

    Measured across the archive: exactly 2 top-level `div.content` on 1,662/1,674 pages
    (`[0]` wraps only the `<h1>`, `[1]` is the body), exactly 1 on 8 card-grid hub pages
    (the whole div IS the body — nothing to drop), and 0 on the 4 docset root pages
    (fall back to the hub-page containers).

    "Top-level" excludes any `div.content` nested inside another match: 10 FAQ pages
    nest one `div.content` per Q&A answer *inside* the real body div. Converting every
    match separately, instead of filtering to top-level first and indexing into that,
    duplicates every answer (measured: 10,408 vs the correct 5,903 chars on one page).
    """
    divs = main.select("div.content")
    top = [d for d in divs if not any(d in other.descendants for other in divs if other is not d)]
    if len(top) == 2:
        return top[1]
    if len(top) == 1:
        return top[0]
    return main.select_one("#ms--hub-page-content") or main.select_one("[data-main-column]") or main


def _category(url: str, include_paths: list[str]) -> str:
    label, _ = category_for(url, include_paths)
    if label == "index":
        return label  # the docset root itself; never touched by the flat/subdir split

    # `category_for`'s own returned prefix is the *derived* section prefix (matched
    # include_path + label), not the matched include_path itself — recovered
    # independently here, using the same longest-prefix rule `category_for` uses.
    path = urlparse(url).path
    matched = next(
        (p for p in sorted(include_paths, key=len, reverse=True) if path.startswith(p)), ""
    )
    flat = _FLAT_DOCSETS.get(matched)
    if flat is None:
        return label
    catchall, real_subdirs = flat
    return label if label in real_subdirs else catchall


def extract(payload: RawPayload) -> Extracted:
    soup = soupify(payload.content)
    main = soup.select_one("main#main") or soup.find("main")

    canonical = meta_content(soup, "meta[property='og:url']") or payload.canonical_url
    description = meta_content(soup, "meta[name='description']", "meta[property='og:description']")
    updated = parse_date(meta_content(soup, "meta[name='ms.date']"))

    # Read from `main` as a whole, BEFORE selecting the body: in the common (1,662-page)
    # shape the `<h1>` lives in the sibling title-only div that `_select_content` never
    # returns as content at all, so reading it off the selected node would find nothing.
    # Never hydration-fragmented on this site (unlike Docusaurus), so a plain read
    # suffices — and unlike docusaurus.py, `og:title` is NOT preferred: it disagrees
    # with `<h1>` on 67% of pages here (SEO rewrites, not truncation).
    title = (first_text(main, "h1") if main is not None else None) or ""

    content = _select_content(main) if main is not None else None

    if content is None:
        markdown = ""
    else:
        # Same invariant docusaurus.py keeps: promote admonitions before strip_chrome,
        # so the boxes are read from their pristine authored shape rather than after the
        # generic stripper (nav/button/hash-link/[hidden]) has touched anything inside.
        _promote_ms_admonitions(content)
        strip_chrome(content, MS_STRIP)
        # Must be `canonical` (the real per-page URL), not a docset root — a wrong
        # generic base silently produces links missing the docset path prefix.
        absolutise_urls(content, canonical)
        markdown = collapse_blank_lines(_to_markdown(content))

    markdown = with_title_heading(markdown, title)

    return Extracted(
        title=title,
        markdown=markdown,
        canonical_url=canonical,
        source_url=payload.url,
        company=payload.company,
        source_id=payload.source_id,
        category=_category(payload.canonical_url, payload.include_paths),
        description=description,
        updated_date=updated,
        breadcrumbs=[],  # <bread-crumbs> is empty at fetch time; never synthesized from the URL
        code_languages=sorted({m.group(1) for m in _FENCE_LANG.finditer(markdown)}),
        extractor=NAME,
        extractor_version=VERSION,
    )
