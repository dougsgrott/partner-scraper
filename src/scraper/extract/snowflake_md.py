"""Extractor for Snowflake's `.md` twins. See docs/snowflake-extractor-plan.md.

Snowflake serves a Markdown twin for every page, but it is Sphinx output, not clean
Markdown: data tables arrive as JSX (`<div className="colwidths-given">` wrapping
`<colgroup>/<thead>/<tbody>` — with **no `<table>` element**), definition lists as
`<dl>/<dt>/<dd>`, callouts as `<div className="newfeat sidebar">`, and inline styling as
`<span className="emph">`. Through `passthrough_md` that markup survives verbatim: 430
pages failed the quality gate and 3,698 more tripped the corpus validator.

This extractor keeps the passthrough pipeline and adds one pass: an **island converter**
that finds allowlisted lowercase-tag islands outside code, parses each with
BeautifulSoup, and converts it to Markdown. Two mechanics are load-bearing:

* Islands are parsed with `html.parser`, never lxml — lxml relocates or drops `tr`/`td`
  that have no `<table>` ancestor, and Snowflake's tables never do.
* Fenced code is protected by sentinel substitution *before* island scanning, because
  fences live inside islands (`<dd>` holds fences, `<blockquote>` wraps them) —
  splitting on fences first would tear the islands apart.

The Anthropic MDX component pass is deliberately absent: Sphinx output has no uppercase
components, and running someone else's converter is the silent-wrong-parser failure the
registry exists to prevent.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup, Comment, Tag
from markdownify import (
    should_remove_whitespace_inside,
    should_remove_whitespace_outside,
)

from ..category import category_for
from . import mdx
from . import passthrough_md as pmd
from .base import Extracted, RawPayload, collapse_blank_lines, with_title_heading
from .html import DocsConverter, absolutise_urls

NAME = "snowflake_md"
VERSION = "6"   # v2: tables holding fenced code explode into labelled blocks;
                # v3: a "code span" crossing a blank line no longer masks islands;
                # v4: leaked page-filter scripts are stripped (openflow/version-history);
                # v5: escaped decor tags on headings dropped (20 occurrences, measured);
                # v6: entity-escaped decor dropped too (68 occurrences in 8 files)

# Every twin opens with the same three-line pointer at llms.txt. Stripping it must
# happen before `with_title_heading`: the page's own `# Title` follows the blockquote,
# and with the blockquote gone the title heading is recognised instead of duplicated.
_DOC_INDEX = re.compile(r"> ## Documentation Index\n(?:>.*\n){1,3}\n*")

# Only tags observed at island top level in the measured corpus (docs/
# snowflake-extractor-plan.md). `table` is deliberately absent — no real one exists, so
# SQL placeholders like `<schema>.<table>` cannot even start a match. Everything not
# listed survives verbatim.
_BLOCK_TAGS = ("div", "dl", "blockquote", "details", "aside", "figure", "p")
_INLINE_TAGS = ("a", "em", "strong", "code", "span", "sup", "sub")
_VOID_TAGS = ("img", "br")

# Like `mdx._OPEN` but lowercase, name-anchored (`<p` must not match `<pre>`), and with
# `\` excluded from the attrs charset so escaped CLI placeholders (`<table\>`,
# `<budget_name\>`) are unmatchable even if a name ever collided.
_OPENER = re.compile(
    r"<(?P<name>" + "|".join(_BLOCK_TAGS + _INLINE_TAGS + _VOID_TAGS) + r")"
    r"(?=[\s/>])"
    r"(?P<attrs>(?:[^>\"'\\]|\"[^\"]*\"|'[^']*')*?)"
    r"(?P<void>/?)>"
)

# Sentinels are letters and digits only, so no Markdown processing can touch them, and
# the dd/blockquote overrides below guarantee they stay at column 0.
_SENTINEL = re.compile(r"ZQFENCE(\d+)QZ")

_TAG_SPAN = re.compile(r"<[^<>]+>")
_JSX_SPACER = re.compile(r"\{['\"]\s*['\"]\}")
_JSX_STYLE = re.compile(r"\s*style=\{\{[^}]*\}\}")

# Sphinx escapes heading decoration as literal `\<code className="samp"\>…\</code\>`
# text — it reads as markup soup in a heading (and leaks into the title, which the first
# heading supplies). All 20 measured occurrences sit on heading lines and use only these
# tags, so the strip is scoped to both; escaped *placeholders* (`\<budget_name\>`) never
# match the tag allowlist and survive.
_HEADING_LINE = re.compile(r"^#{1,6} .*$", re.MULTILINE)
_HEADING_DECOR = re.compile(r"\\</?(?:code|em|strong|span|sup|sub)\b[^>\n]*?\\>")

# The same decor also arrives entity-escaped inside link labels
# (`[&lt;code className="samp"&gt;…&lt;/code&gt;!ADD_REGEX](…)` — 68 occurrences in 8
# files, all the custom_classifier family). Left alone it reads as markup soup, and
# worse: BeautifulSoup *decodes* entities, so a label passing through an island came
# back out as real `<code>` tags. Same tag allowlist; entity-escaped placeholders
# (`&lt;budget_name&gt;`, 2,388 occurrences) never match it and survive.
_ENTITY_DECOR = re.compile(r"&lt;/?(?:code|em|strong|span|sup|sub)\b[^&\n]*?&gt;")

# `openflow/version-history` ships its interactive filter — a JavaScript function and a
# JSX widget — serialized straight into the `.md` twin (a bug in Snowflake's twin
# generator; observed 2026-09-23 on exactly this one page). The leak has a structural
# signature: it opens on a regex-array row (`[/^…]],` — a shape prose cannot produce)
# and runs until the next heading. The density guard keeps this from ever firing on a
# page that merely *documents* such a row.
_LEAKED_ROW = re.compile(r"^\[/\^.*\]\],?$", re.MULTILINE)
_JS_LINE = re.compile(r"[;{}\]\),>]$|^//|^const |^let |^if |^return|^}")


def _strip_leaked_script(text: str) -> str:
    """Drop a leaked page-filter script. Runs on fence-protected text only.

    Conservative on purpose: the region must open on a leaked regex-array row, must not
    contain a protected fence (stripping one would delete real code), and at least 70%
    of its lines must look like JavaScript/JSX.
    """
    match = _LEAKED_ROW.search(text)
    if match is None:
        return text
    heading = re.compile(r"^#{1,6} ", re.MULTILINE).search(text, match.start())
    end = heading.start() if heading else len(text)
    region = text[match.start():end]
    if _SENTINEL.search(region):
        return text
    lines = [line.strip() for line in region.splitlines() if line.strip()]
    jsish = sum(1 for line in lines if _JS_LINE.search(line))
    if not lines or jsish / len(lines) < 0.7:
        return text
    return text[: match.start()] + text[end:]


class SnowflakeConverter(DocsConverter):
    """DocsConverter that treats text nodes as the Markdown they already are."""

    def process_text(self, el, parent_tags=None):
        """Parent behaviour minus whitespace normalisation.

        markdownify collapses blank lines inside text nodes; Snowflake's `<dd>` and
        `<div>` bodies *are* Markdown, so that collapse would fuse their paragraphs and
        lists. The adjacent-to-block-element stripping is kept — it is what keeps
        whitespace-only nodes between `<tr>`s out of the table rows.
        """
        if parent_tags is None:
            parent_tags = set()
        text = str(el) or ""
        if "_noformat" not in parent_tags:
            text = self.escape(text, parent_tags)
        if should_remove_whitespace_outside(el.previous_sibling) or (
            should_remove_whitespace_inside(el.parent) and not el.previous_sibling
        ):
            text = text.lstrip(" \t\r\n")
        if should_remove_whitespace_outside(el.next_sibling) or (
            should_remove_whitespace_inside(el.parent) and not el.next_sibling
        ):
            text = text.rstrip()
        return text

    def convert_dt(self, el, text, parent_tags):
        """A bold-term lead-in — the same shape `mdx.py` gives LABELLED sections."""
        text = " ".join((text or "").split())
        if "_inline" in parent_tags:
            return f" {text} "
        return f"\n\n**{text}**\n" if text else "\n"

    def convert_dd(self, el, text, parent_tags):
        """Unindented, unlike markdownify's 4-space pandoc style.

        Indentation would turn a fence sentinel restored inside a definition into an
        indented code block — or break the fence outright.
        """
        text = (text or "").strip()
        if "_inline" in parent_tags:
            return f" {text} "
        return f"\n\n{text}\n\n" if text else "\n"

    def convert_td(self, el, text, parent_tags):
        return " " + self._cell(text) + " |"

    def convert_th(self, el, text, parent_tags):
        return " " + self._cell(text) + " |"

    @staticmethod
    def _cell(text: str) -> str:
        """Cells hold Markdown, so a literal `|` would end the cell early."""
        return " ".join((text or "").split()).replace("|", "\\|")

    def convert_blockquote(self, el, text, parent_tags):
        """Unwrap a blockquote that wraps fenced code; quote everything else.

        1,717 files wrap fences in `<blockquote>`. Quoted, the fence becomes `> ``` ` —
        invisible to the fence checker and the validator's code stripper, so the code
        inside would leak into the markup scans.
        """
        if _SENTINEL.search(text or ""):
            return f"\n\n{(text or '').strip()}\n\n"
        return super().convert_blockquote(el, text, parent_tags)

    def convert_span(self, el, text, parent_tags):
        """`emph` spans are emphasis; every other span (`colon`, footnote brackets,
        labels) contributes only its text."""
        if "emph" in (el.get("class") or []):
            inner = (text or "").strip()
            return f"*{inner}*" if inner else ""
        return text or ""

    def convert_summary(self, el, text, parent_tags):
        text = " ".join((text or "").split())
        return f"\n\n**{text}**\n\n" if text else "\n"


def _normalise_jsx(source: str) -> str:
    """Make an island's JSX parseable as HTML. Runs on island source only.

    `style={{…}}` must go before parsing — an unquoted `{{width:` value confuses the
    tokeniser. `className=` becomes `class=` only inside tag spans, so prose that
    mentions className is never rewritten; without it `html.parser` lowercases the
    attribute to `classname` and every CSS class selector goes blind.
    """
    source = _JSX_SPACER.sub(" ", source)
    source = _JSX_STYLE.sub("", source)
    return _TAG_SPAN.sub(lambda m: m.group(0).replace("className=", "class="), source)


def _promote_sidebars(root: Tag) -> None:
    """Snowflake's `newfeat`/`previewfeat sidebar` boxes → the house admonition shape.

    A local twin of `html.promote_admonitions` (Docusaurus selectors) rather than a
    parameterisation of it: editing `html.py` would churn the docusaurus/nextjs body
    fingerprints, and the change feed would read that as our churn on every Databricks
    page. Parameterise the shared one when a third consumer appears.
    """
    for box in root.select(".newfeat.sidebar, .previewfeat.sidebar"):
        title = box.select_one(".sidebar-title")
        if title is not None:
            label = title.get_text(" ", strip=True)
            title.decompose()
        else:
            label = "Note"
        quote = BeautifulSoup("<blockquote></blockquote>", "html.parser").blockquote
        quote.append(BeautifulSoup(f"<p><strong>{label}:</strong></p>", "html.parser").p)
        for child in list(box.children):
            quote.append(child.extract() if isinstance(child, Tag) else child)
        box.replace_with(quote)


def _explode_tables_with_code(fragment: Tag) -> None:
    """A pipe-table row is one line, so a cell holding fenced code cannot survive it.

    ~20 reference pages put a whole SQL example inside a `<td>` (invisible to the
    original inventory: those pages were among the 430 the gate had rejected). Their
    tables become labelled blocks — `**Header:**` then the cell's content — which keeps
    every fence at column 0 at the cost of tabular alignment on just those tables.
    """
    for tbody in fragment.find_all("tbody"):
        if not tbody.find(string=lambda s: bool(_SENTINEL.search(str(s)))):
            continue
        container = tbody.parent
        thead = container.find("thead") if container else None
        headers = [" ".join(th.get_text(" ", strip=True).split())
                   for th in (thead.find_all("th") if thead else [])]
        exploded = BeautifulSoup("<div></div>", "html.parser").div
        for row in tbody.find_all("tr", recursive=False):
            for i, cell in enumerate(row.find_all(["td", "th"], recursive=False)):
                if i < len(headers) and headers[i]:
                    exploded.append(
                        BeautifulSoup(f"<p><strong>{headers[i]}:</strong></p>", "html.parser").p
                    )
                holder = BeautifulSoup("<div></div>", "html.parser").div
                for child in list(cell.children):
                    holder.append(child.extract())
                exploded.append(holder)
        if thead is not None:
            thead.decompose()
        tbody.replace_with(exploded)


def _convert_island(source: str, name: str, base_url: str) -> str:
    if name == "br":
        # convert_soup strips its own trailing whitespace, which eats the newline of a
        # lone `<br />`'s hard break — emit it directly instead of parsing one tag.
        return "\\\n"
    fragment = BeautifulSoup(_normalise_jsx(source), "html.parser")
    for comment in fragment.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    _explode_tables_with_code(fragment)
    _promote_sidebars(fragment)
    for img in fragment.select("img[src]"):
        img["src"] = img["src"].strip()
    absolutise_urls(fragment, base_url)
    markdown = SnowflakeConverter(
        heading_style="ATX",
        bullets="-",
        escape_underscores=False,
        escape_asterisks=False,
        # A two-space hard break would not survive `collapse_blank_lines`, which
        # right-strips every line; the backslash form does.
        newline_style="backslash",
    ).convert_soup(fragment)
    if name in _INLINE_TAGS:
        return markdown.strip("\n")
    if name in _VOID_TAGS:
        return markdown
    return f"\n\n{markdown.strip()}\n\n"


def convert_islands(body: str, base_url: str) -> str:
    """Convert every allowlisted HTML/JSX island outside code to Markdown."""
    fences: list[str] = []

    def stash(match: re.Match) -> str:
        fences.append(match.group(0))
        return f"ZQFENCE{len(fences) - 1}QZ"

    text = mdx.FENCE_BLOCK.sub(stash, body)
    # `{' '}` spacers sit in prose *next to* islands, not inside them, so they are
    # cleaned at body level — after fence protection, so code keeps its braces.
    text = _JSX_SPACER.sub(" ", text)
    text = _ENTITY_DECOR.sub("", text)
    text = _strip_leaked_script(text)
    # A page documenting `'<details>'` in inline code must keep it. Spans are computed
    # on the input once; scanning emits output separately, so they stay valid. A span
    # crossing a blank line is not inline code (CommonMark forbids it) — it is a stray
    # prose backtick pairing with a distant one, and masking it would hide real islands
    # (`data-types-datetime` lost nine that way).
    code_spans = [m.span() for m in mdx.INLINE_CODE.finditer(text)
                  if "\n\n" not in m.group(0)]

    out: list[str] = []
    pos = 0
    while (match := _OPENER.search(text, pos)) is not None:
        if any(start <= match.start() < end for start, end in code_spans):
            out.append(text[pos : match.end()])
            pos = match.end()
            continue

        name = match.group("name")
        if name in _VOID_TAGS or match.group("void"):
            island_end = match.end()
        else:
            close = mdx._find_close(text, name, match.end())
            if close is None:  # unclosed: never eat the rest of the page
                out.append(text[pos : match.end()])
                pos = match.end()
                continue
            island_end = close[1]

        out.append(text[pos : match.start()])
        out.append(_convert_island(text[match.start() : island_end], name, base_url))
        pos = island_end
    out.append(text[pos:])

    return _SENTINEL.sub(lambda m: fences[int(m.group(1))], "".join(out))


def extract(payload: RawPayload) -> Extracted:
    meta, body = pmd.split_frontmatter(payload.text)  # vacuous today; cheap resilience
    body = _DOC_INDEX.sub("", body, count=1) if body.startswith("> ## Documentation Index") else body
    # Before the title fallback: the decorated heading is usually the title source.
    body = _HEADING_LINE.sub(lambda m: _HEADING_DECOR.sub("", m.group(0)), body)
    body = collapse_blank_lines(body)

    title = str(meta.get("title") or "").strip()
    if not title:
        heading = pmd._FIRST_HEADING.search(body)
        title = heading.group(1).strip() if heading else pmd._title_from_url(payload.canonical_url)

    canonical = str(meta.get("url") or "").strip() or payload.canonical_url.removesuffix(".md")
    category, _ = category_for(canonical, payload.include_paths)

    body = convert_islands(body, canonical)
    body = collapse_blank_lines(body)  # safe twice; tidies converter output
    body = with_title_heading(pmd.absolutise_links(body, canonical), title)

    return Extracted(
        title=title,
        markdown=body,
        canonical_url=canonical,
        source_url=payload.url,
        company=payload.company,
        source_id=payload.source_id,
        category=category,
        description=(str(meta["description"]).strip() if meta.get("description") else None),
        code_languages=sorted({m.group(1) for m in pmd._FENCE_LANG.finditer(body)}),
        extractor=NAME,
        extractor_version=VERSION,
    )
