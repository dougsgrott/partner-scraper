"""Extraction: the contract, the quality gate, and the real defects found by reading output.

Every "regression" test here corresponds to something that actually went wrong against the
live corpus in step 5, not a hypothetical.
"""

from __future__ import annotations

from datetime import date

import pytest

from scraper.category import category_for, slug_for
from scraper.extract import RawPayload, extract_payload
from scraper.extract.base import check_quality, collapse_blank_lines, parse_date
from scraper.extract.html import code_text, soupify
from scraper.extract.passthrough_md import split_frontmatter
from scraper.records import Extracted


def payload(content: bytes, url="https://docs.databricks.com/aws/en/delta/tutorial",
            include=("/aws/en/",)) -> RawPayload:
    return RawPayload(url=url, company="databricks", source_id="databricks-docs",
                      content=content, content_type="text/html", final_url=url,
                      include_paths=list(include))


def extracted(**kw) -> Extracted:
    base = {"title": "T", "markdown": "x" * 300, "canonical_url": "u", "source_url": "u",
            "company": "c", "source_id": "s", "category": "cat"}
    return Extracted(**{**base, **kw})


# --- category (PLAN.md §7.3) ----------------------------------------------

def test_category_from_url_path():
    assert category_for("https://docs.databricks.com/aws/en/delta/x", ["/aws/en/"])[0] == "delta"
    assert category_for("https://platform.claude.com/docs/en/api/messages", ["/docs/en/"])[0] == "api"


def test_section_root_is_not_named_after_the_locale():
    """`/aws/en/` must not become category "en"."""
    assert category_for("https://docs.databricks.com/aws/en/", ["/aws/en/"])[0] == "index"
    assert category_for("https://platform.claude.com/cookbook/", ["/cookbook/"])[0] == "index"


def test_slug_is_stable_and_safe():
    assert slug_for("https://x.com/aws/en/delta/") == "aws-en-delta"
    assert slug_for("https://x.com/") == "index"


# --- quality gate (PLAN.md §7.2) ------------------------------------------

def test_short_body_is_rejected():
    assert not check_quality(extracted(markdown="tiny")).ok


def test_genuine_short_reference_page_is_accepted():
    """A 120-char error-condition stub is a real page; the SPA shell (31 chars) is not."""
    assert check_quality(extracted(markdown="x" * 120)).ok
    assert not check_quality(extracted(markdown="x" * 31)).ok


def test_error_markers_match_the_title_not_the_body():
    """REGRESSION: docs *about* errors legitimately contain error phrases.

    `/error-messages/hdfs-http-error-error-class` documents "404 Not Found", and a page on
    Kinesis permissions documents "access denied". Body matching rejected both.
    """
    assert check_quality(extracted(markdown="Status 404 Not Found. " + "x" * 300)).ok
    assert check_quality(extracted(markdown="This raises access denied. " + "x" * 300)).ok
    assert not check_quality(extracted(title="Page Not Found")).ok


def test_missing_title_is_rejected():
    assert not check_quality(extracted(title="  ")).ok


def test_unclosed_fence_is_rejected():
    assert not check_quality(extracted(markdown="```py\ncode\n" + "x" * 300)).ok


def test_longer_fence_around_nested_markdown_is_accepted():
    """REGRESSION: counting ``` is wrong — a block quoting Markdown opens with ````."""
    body = "````md\n``` shell\necho hi\n```\n````\n" + "x" * 300
    assert check_quality(extracted(markdown=body)).ok


def test_markup_check_ignores_fenced_code():
    """REGRESSION: a docs page shipping a React example is not a failed conversion."""
    jsx = "```jsx\n" + "<div><span/></div>\n" * 6 + "```\n" + "x" * 300
    assert check_quality(extracted(markdown=jsx)).ok
    assert not check_quality(extracted(markdown="<div><span><section><nav><div><span>" * 3)).ok


# --- helpers ---------------------------------------------------------------

def test_parse_date_formats():
    assert parse_date("Last updated on Jul 10, 2026") == date(2026, 7, 10)
    assert parse_date("July 10, 2026") == date(2026, 7, 10)
    assert parse_date("2026-07-10") == date(2026, 7, 10)
    assert parse_date("nonsense") is None
    assert parse_date(None) is None


def test_collapse_blank_lines():
    assert collapse_blank_lines("a\n\n\n\nb   \n") == "a\n\nb\n"


# --- HTML machinery --------------------------------------------------------

def test_comments_are_stripped_before_text_extraction():
    """REGRESSION: hydration comments split text nodes and mangle every title and paragraph."""
    html = "<h1>What is <!-- -->Delta Lake<!-- --> in <!-- -->Databricks<!-- -->?</h1>"
    assert soupify(html).h1.get_text() == "What is Delta Lake in Databricks?"


def test_code_lines_keep_their_newlines():
    """REGRESSION: Docusaurus puts each line in a span with no newline of its own."""
    html = (
        '<pre class="language-python"><code>'
        '<span class="token-line">import ray</span>'
        '<span class="token-line">import os</span>'
        "</code></pre>"
    )
    assert code_text(soupify(html).pre) == "import ray\nimport os"


# --- docusaurus extractor --------------------------------------------------

DOC_HTML = """
<html><head>
<meta property="og:title" content="What is Delta Lake? | Databricks on AWS"/>
<meta name="description" content="Delta Lake is a storage layer."/>
<meta property="og:url" content="https://docs.databricks.com/aws/en/delta/tutorial"/>
</head><body>
<nav class="theme-doc-breadcrumbs"><a>Tables</a><a>Delta Lake</a></nav>
<article>
  <div class="theme-doc-toc-mobile">ON THIS PAGE</div>
  <div class="theme-last-updated">Last updated on Jul 10, 2026</div>
  <div class="theme-doc-markdown markdown">
    <header><h1>What is <!-- -->Delta Lake<!-- -->?</h1></header>
    <p>Intro text that is long enough to pass the quality gate. %s</p>
    <p>See <a href="/aws/en/lakehouse/acid">ACID</a>.</p>
    <p><img src="data:image/png;base64,AAAA" alt="check marked yes"/> Databricks SQL</p>
    <div class="theme-admonition theme-admonition-note admonition">
      <div class="admonitionHeading_x">note</div>
      <div class="admonitionContent_y"><p>Careful here.</p></div>
    </div>
    <pre class="prism-code language-sql"><code>
      <span class="token-line">SELECT 1</span><span class="token-line">FROM t</span>
    </code></pre>
  </div>
</article></body></html>
""" % ("filler " * 40)


@pytest.fixture
def doc():
    record, quality = extract_payload(payload(DOC_HTML.encode()), "docusaurus")
    return record, quality


def test_docusaurus_extraction_passes_quality(doc):
    _record, quality = doc
    assert quality.ok, quality


def test_title_comes_from_og_title_without_the_site_suffix(doc):
    assert doc[0].title == "What is Delta Lake?"


def test_metadata_is_captured(doc):
    record = doc[0]
    assert record.description == "Delta Lake is a storage layer."
    assert record.updated_date == date(2026, 7, 10)
    assert record.breadcrumbs == ["Tables", "Delta Lake"]
    assert record.category == "delta"


def test_the_page_keeps_its_own_h1(doc):
    """REGRESSION: Docusaurus wraps the `<h1>` in a `<header>` *inside* the content root.

    Stripping every `<header>` therefore deleted the title from the body of all 5,735
    Databricks pages — the frontmatter still had it, so nothing failed; the documents
    simply started mid-sentence.
    """
    assert doc[0].markdown.lstrip().startswith("# What is Delta Lake?")


def test_chrome_is_excluded_from_the_body(doc):
    body = doc[0].markdown
    assert "ON THIS PAGE" not in body
    assert "Last updated on" not in body


def test_relative_links_are_absolutised(doc):
    """REGRESSION: `](/aws/en/…)` resolves nowhere once the file is off the site."""
    assert "https://docs.databricks.com/aws/en/lakehouse/acid" in doc[0].markdown


def test_base64_images_become_alt_text(doc):
    """REGRESSION: inlined data: URIs were 13% of the whole corpus."""
    body = doc[0].markdown
    assert "data:image" not in body
    assert "(check marked yes)" in body


def test_admonition_label_is_not_duplicated(doc):
    body = doc[0].markdown
    assert "> **Note:**" in body
    assert body.count("note") <= 1, "the site's own label div must be consumed, not repeated"


def test_code_fence_carries_its_language(doc):
    assert "```sql" in doc[0].markdown
    assert "SELECT 1\nFROM t" in doc[0].markdown
    assert doc[0].code_languages == ["sql"]


# --- passthrough_md extractor ----------------------------------------------

MD = b"""---
title: Glossary
url: https://platform.claude.com/docs/en/about-claude/glossary
description: Key terms.
---

## Context window

The context window refers to the amount of text.

```python
x = 1
```
"""


@pytest.fixture
def md_record():
    content = MD.replace(
        b"The context window refers to the amount of text.",
        b"See [prompt caching](/docs/en/build-with-claude/prompt-caching) and `[string]()`.\n\n"
        b"```md\n[example](/still/an/example)\n```",
    )
    payload = RawPayload(url="https://platform.claude.com/docs/en/about-claude/glossary",
                         company="anthropic", source_id="anthropic-docs", content=content,
                         content_type="text/markdown",
                         final_url="https://platform.claude.com/docs/en/about-claude/glossary.md",
                         include_paths=["/docs/en/"])
    return extract_payload(payload, "passthrough_md")[0]


def test_frontmatter_split():
    meta, body = split_frontmatter(MD.decode())
    assert meta["title"] == "Glossary"
    assert body.lstrip().startswith("## Context window")


def test_frontmatter_absent_is_not_an_error():
    assert split_frontmatter("# Just a heading") == ({}, "# Just a heading")


def test_passthrough_keeps_the_body_verbatim():
    p = RawPayload(url="https://platform.claude.com/docs/en/about-claude/glossary",
                   company="anthropic", source_id="anthropic-docs", content=MD,
                   content_type="text/markdown",
                   final_url="https://platform.claude.com/docs/en/about-claude/glossary.md",
                   include_paths=["/docs/en/"])
    record, _quality = extract_payload(p, "passthrough_md")
    assert record.title == "Glossary"
    assert record.description == "Key terms."
    assert record.code_languages == ["python"]
    assert "## Context window" in record.markdown


def test_category_ignores_the_md_fetch_suffix():
    """REGRESSION: category came from the `.md` URL, creating a dir named "get-started.md"."""
    p = RawPayload(url="https://platform.claude.com/docs/en/get-started",
                   company="anthropic", source_id="anthropic-docs",
                   content=b"# Start\n\n" + b"x" * 300, content_type="text/markdown",
                   final_url="https://platform.claude.com/docs/en/get-started.md",
                   include_paths=["/docs/en/"])
    record, _ = extract_payload(p, "passthrough_md")
    assert record.category == "get-started"
    assert not record.canonical_url.endswith(".md")


def test_rooted_links_are_absolutised(md_record):
    """REGRESSION: `](/docs/en/…)` in the served Markdown resolves nowhere off-site."""
    assert "https://platform.claude.com/docs/en/build-with-claude/prompt-caching" in md_record.markdown


def test_links_inside_code_fences_are_left_alone(md_record):
    assert "](/still/an/example)" in md_record.markdown


def test_empty_link_targets_are_left_alone(md_record):
    """The API reference emits `[string]()` for unlinked type names — not a broken link."""
    assert "[string]()" in md_record.markdown


def test_the_document_opens_with_its_title(md_record):
    assert md_record.markdown.startswith("# Glossary\n")


def test_a_title_is_never_stated_twice():
    """Reference pages already open with their own name, one level down."""
    body = b"---\ntitle: List Tunnels\nurl: https://platform.claude.com/docs/en/api/x\n---\n\n"
    body += b"## List Tunnels\n\n" + b"Body. " * 40
    record, _ = extract_payload(
        RawPayload(url="https://platform.claude.com/docs/en/api/x", company="anthropic",
                   source_id="anthropic-docs", content=body, content_type="text/markdown",
                   final_url="https://platform.claude.com/docs/en/api/x.md",
                   include_paths=["/docs/en/"]),
        "passthrough_md")
    assert record.markdown.startswith("## List Tunnels")


def test_every_extractor_has_a_fingerprint():
    from scraper.extract import registry

    prints = {name: registry.output_fingerprint(name) for name in registry.implemented()}
    assert all(prints.values()), prints
    assert len(set(prints.values())) == len(prints), "each module must hash to its own value"


def test_every_extractor_has_a_body_fingerprint():
    from scraper.extract import registry

    prints = {name: registry.body_fingerprint(name) for name in registry.implemented()}
    assert all(prints.values()), prints
    assert len(set(prints.values())) == len(prints), "each module must hash to its own value"


def test_the_two_fingerprints_are_not_the_same_hash():
    """`body_fingerprint` must cover strictly less than `output_fingerprint`.

    If they ever coincide, the writer and layout have crept back into the attribution
    input, which is exactly the bug the split exists to fix: a one-line `writer.py` edit
    reported 594 genuine vendor changes as our own churn.
    """
    from scraper.extract import registry

    for name in registry.implemented():
        assert registry.body_fingerprint(name) != registry.output_fingerprint(name), name


def test_fingerprints_are_stable_across_processes():
    """A set iterates in a process-dependent order; an unstable hash would attribute
    every page to us on every run. Both fingerprints sort before hashing — assert it in a
    *separate interpreter*, since within one process the ordering happens to be fixed."""
    import subprocess
    import sys

    code = (
        "from scraper.extract import registry;"
        "print(registry.body_fingerprint('docusaurus'), registry.output_fingerprint('docusaurus'))"
    )
    runs = {
        subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       check=True).stdout.strip()
        for _ in range(3)
    }
    assert len(runs) == 1, runs


def test_an_unknown_extractor_has_neither_fingerprint():
    from scraper.extract import registry

    assert registry.body_fingerprint("nope") is None
    assert registry.output_fingerprint("nope") is None


def test_unknown_extractor_raises():
    with pytest.raises(KeyError):
        extract_payload(payload(b"<html></html>"), "nope")


def test_only_a_real_404_counts_as_gone():
    """A timeout or a 5xx must never be read as a deletion.

    `record_error` is used for every acquisition failure, so the status code is the only
    thing separating "the vendor removed this page" from "the network was unhappy".
    """
    from scraper.extract import _is_gone

    assert _is_gone({"state": "fetch_error", "status_code": 404})
    assert _is_gone({"state": "fetch_error", "status_code": 410})
    assert not _is_gone({"state": "fetch_error", "status_code": 503})
    assert not _is_gone({"state": "fetch_error", "status_code": None})
    assert not _is_gone({"state": "ok", "status_code": 404})


# --- snowflake_md extractor (docs/snowflake-extractor-plan.md) --------------

SNOWFLAKE_MD = b"""> ## Documentation Index
> Fetch the complete documentation index at: https://docs.snowflake.com/llms.txt
> Use this file to discover all available pages before exploring further.

# Working with widgets

Use [the overview](/en/user-guide/widgets) or `CREATE WIDGET <widget_name\\>` with
`<schema>.<table>` names. The CLI prints '`<details>`' when done. A budget needs
<budget_name\\> set{' '}first.

<div className="newfeat sidebar">

<div className="sidebar-title">

Supported regions

</div>

Available to all accounts.

</div>

<dl className="field-list">
<dt>Before the change<span className="colon">:</span></dt>
<dd>

Widgets ran <span className="emph">slowly</span>, as in:

```sql
SELECT * FROM widgets;
```

</dd>
</dl>

<div className="colwidths-given">

  <colgroup>
    <col style={{width: "50.0%"}} />
    <col style={{width: "50.0%"}} />
  </colgroup>
  <thead>
    <tr>
      <th>Privilege</th>
      <th>Purpose</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>**CREATE WIDGET**</td>
      <td>Required for `a|b` [links](/en/grants)</td>
    </tr>
  </tbody>
</div>

<div className="colwidths-auto">

| Name | Type |
| --- | --- |
| id | INT |

</div>

<div className="colwidths-auto">
  <tbody>
    <tr>
      <td>crossed</td>
      <td>case</td>
    </tr>
  </tbody>
</div>

<blockquote>

```python
print("wrapped")
```

</blockquote>

<blockquote>

A real quotation.

</blockquote>

Press Enter<br /> then <code className="samp">RUN</code> and see
<sup><a href="#footnote-1">[1]</a></sup> below.

<aside class="footnote brackets" id="footnote-1" role="note">
<span class="label"><span class="fn-bracket">[</span>1<span class="fn-bracket">]</span></span>
Latency is approximate.
</aside>

<details>
<summary>Applies to</summary>

- SQL Server

</details>

<img src="/static/images/widget.png " alt="widget panel" style={{width: "960px"}} />

<a id="label-widget-status"></a>

See [](#label-widget-status) and the %sncshort% docs.

```jsx
<div className="colwidths-given">kept verbatim</div>
```
"""


@pytest.fixture
def snow():
    url = "https://docs.snowflake.com/en/user-guide/widgets.md"
    return extract_payload(
        RawPayload(url=url, company="snowflake", source_id="snowflake-docs",
                   content=SNOWFLAKE_MD, content_type="text/markdown", final_url=url,
                   include_paths=["/en/"]),
        "snowflake_md",
    )


def test_snowflake_output_passes_the_gate_and_the_validator_regexes(snow):
    """The strongest single assertion: judged by the validator's own LEAKS patterns."""
    import re

    from scraper.extract import mdx

    record, quality = snow
    assert quality.ok, quality
    prose = mdx.strip_code(record.markdown)
    assert not re.search(r"<(?:div|span|section|nav|header|footer)\b", prose)
    assert not re.search(r'\sclass="', prose)


def test_the_documentation_index_header_is_stripped_and_the_title_stated_once(snow):
    """REGRESSION: every twin opens with the same 3-line blockquote, which also made
    `with_title_heading` inject a second H1 above the page's own."""
    record, _ = snow
    assert "Documentation Index" not in record.markdown
    assert record.markdown.startswith("# Working with widgets")
    assert record.markdown.count("# Working with widgets") == 1


def test_a_jsx_table_becomes_a_pipe_table_with_markdown_cells_intact(snow):
    """REGRESSION: 1,775 files carry `<div className="colwidths-given">` tables with no
    `<table>` element; their cells hold Markdown and the odd literal pipe."""
    record, _ = snow
    assert "| Privilege | Purpose |" in record.markdown
    assert "| --- | --- |" in record.markdown
    assert "**CREATE WIDGET**" in record.markdown
    assert "`a\\|b`" in record.markdown
    assert "[links](https://docs.snowflake.com/en/grants)" in record.markdown
    assert "<td>" not in record.markdown and "colgroup" not in record.markdown


def test_a_pipe_table_wrapped_in_colwidths_auto_is_unwrapped_not_converted(snow):
    """908 files wrap an already-valid pipe table in a bare div."""
    record, _ = snow
    assert "| Name | Type |\n| --- | --- |\n| id | INT |" in record.markdown


def test_the_crossed_class_case_converts_because_dispatch_is_on_content(snow):
    """REGRESSION: 3 `colwidths-auto` divs hold real `<tbody>` markup — class lies."""
    record, _ = snow
    assert "| crossed | case |" in record.markdown
    assert "<tbody>" not in record.markdown


def test_a_fence_inside_a_definition_stays_at_column_zero_and_balanced(snow):
    """markdownify's pandoc dd style indents 4 spaces, which would turn the restored
    fence into an indented code block."""
    record, _ = snow
    assert "\n```sql\nSELECT * FROM widgets;\n```" in record.markdown
    assert "**Before the change:**" in record.markdown
    assert "*slowly*" in record.markdown


def test_a_blockquote_around_a_fence_is_unwrapped_but_prose_stays_quoted(snow):
    """REGRESSION: 1,717 files wrap fences in `<blockquote>`; `> ``` ` breaks the fence
    for every downstream code-stripper."""
    record, _ = snow
    assert '\n```python\nprint("wrapped")\n```' in record.markdown
    assert "> ```" not in record.markdown
    assert "> A real quotation." in record.markdown


def test_a_sidebar_becomes_the_house_admonition(snow):
    record, _ = snow
    assert "> **Supported regions:**" in record.markdown


def test_sql_placeholders_and_code_examples_survive_byte_identical(snow):
    """MUST NOT FIRE: `<widget_name\\>`-style CLI placeholders, `<schema>.<table>`,
    inline-code `'<details>'`, and a fenced JSX example are not islands."""
    record, _ = snow
    assert "`CREATE WIDGET <widget_name\\>`" in record.markdown
    assert "`<schema>.<table>`" in record.markdown
    assert "'`<details>`'" in record.markdown
    assert "<budget_name\\>" in record.markdown
    assert '<div className="colwidths-given">kept verbatim</div>' in record.markdown


def test_no_jsx_or_sentinel_residue_in_the_output(snow):
    record, _ = snow
    from scraper.extract import mdx

    prose = mdx.strip_code(record.markdown)
    for residue in ("className=", "style={{", "{' '}", "ZQFENCE"):
        assert residue not in prose, residue


def test_inline_conversions_and_footnotes_flatten(snow):
    record, _ = snow
    assert "Press Enter\\\n" in record.markdown            # <br /> hard break (backslash
    # form: the two-space form would not survive `collapse_blank_lines`'s rstrip)
    assert "`RUN`" in record.markdown                      # code.samp
    assert "[1] Latency is approximate." in " ".join(record.markdown.split())
    assert "[](#label-widget-status)" in record.markdown   # deferred by design
    assert '<a id="label-widget-status">' not in record.markdown
    assert "%sncshort%" in record.markdown                 # deferred by design


def test_the_image_src_is_absolutised(snow):
    record, _ = snow
    assert "![widget panel](https://docs.snowflake.com/static/images/widget.png)" in record.markdown


def test_snowflake_canonical_and_category_drop_the_md_suffix(snow):
    record, _ = snow
    assert record.canonical_url == "https://docs.snowflake.com/en/user-guide/widgets"
    assert record.category == "user-guide"


def test_a_table_whose_cell_holds_a_fence_explodes_into_labelled_blocks():
    """REGRESSION: ~20 reference pages put a whole SQL example inside a `<td>`; a pipe
    row is one line, so folding the cell swallowed a fence marker mid-line and the page
    failed `code_fences_closed`. Invisible to the original inventory — those pages were
    among the 430 the gate had rejected."""
    body = b"""# Example queries

<div className="colwidths-given">
  <thead>
    <tr><th>Prompt</th><th>Query</th></tr>
  </thead>
  <tbody>
    <tr>
      <td>Top zip codes</td>
      <td>

<div style={{fontSize: "0.7em"}}>

```sql
SELECT zip FROM t
ORDER BY 1;
```

</div>

</td>
    </tr>
  </tbody>
</div>
""" + b"x" * 300
    url = "https://docs.snowflake.com/en/collaboration/ref.md"
    record, quality = extract_payload(
        RawPayload(url=url, company="snowflake", source_id="snowflake-docs",
                   content=body, content_type="text/markdown", final_url=url,
                   include_paths=["/en/"]),
        "snowflake_md",
    )
    assert quality.ok, quality
    assert "**Prompt:**\n\nTop zip codes" in record.markdown
    assert "**Query:**" in record.markdown
    assert "\n```sql\nSELECT zip FROM t\nORDER BY 1;\n```" in record.markdown
    assert "|" not in record.markdown.replace("\\|", "")  # no half-built pipe rows


def test_a_leaked_page_filter_script_is_stripped_but_documented_js_is_not():
    """REGRESSION: openflow/version-history serializes its interactive filter — JS plus
    a JSX widget — straight into the `.md` twin, which put a `<section` (inside a JS
    comment) into the corpus. A page that merely *documents* a regex-array row in a
    fence, or shows one row amid prose, must keep it."""
    leaked = b"""# Version history

Intro paragraph about versions.

[/^AWS Agent\\b/i, ['deployment']],
[/^Runtime\\b/i, ['runtime']],
];
const trimmed = (text || '').trim();
if (!filter) return;
// wraps groups in <section data-section="...">
const wire = () => {
};

## September 22, 2026

Real release note.
""" + b"x" * 300
    url = "https://docs.snowflake.com/en/user-guide/versions.md"
    record, quality = extract_payload(
        RawPayload(url=url, company="snowflake", source_id="snowflake-docs",
                   content=leaked, content_type="text/markdown", final_url=url,
                   include_paths=["/en/"]),
        "snowflake_md",
    )
    assert quality.ok, quality
    assert "<section" not in record.markdown
    assert "openflow" not in record.markdown  # nothing of the script survives
    assert "Intro paragraph about versions." in record.markdown
    assert "## September 22, 2026" in record.markdown
    assert "Real release note." in record.markdown

    documented = b"""# Filter patterns

A fenced example:

```js
[/^AWS Agent\\b/i, ['deployment']],
```

And prose explaining that `[/^X/, ['y']],` rows map components to categories, at length.
""" + b"x" * 300
    record, quality = extract_payload(
        RawPayload(url=url, company="snowflake", source_id="snowflake-docs",
                   content=documented, content_type="text/markdown", final_url=url,
                   include_paths=["/en/"]),
        "snowflake_md",
    )
    assert quality.ok, quality
    assert "[/^AWS Agent\\b/i, ['deployment']]," in record.markdown  # fence kept
    assert "rows map components to categories" in record.markdown


def test_escaped_decor_tags_on_headings_are_dropped_but_placeholders_kept():
    """REGRESSION: Sphinx escapes heading styling as literal `\\<code className=…\\>`
    text; the first-heading title fallback then put markup soup into 11 titles. An
    escaped *placeholder* like `\\<budget_name\\>` in prose is content."""
    body = (b"# \\<code className=\"samp\"\\>\\<em\\>custom_classifier\\</em\\>"
            b"\\</code\\>!DELETE_CATEGORY\n\n"
            b"Set \\<budget_name\\> before you begin.\n\n" + b"x" * 300)
    url = "https://docs.snowflake.com/en/sql-reference/delete-category.md"
    record, quality = extract_payload(
        RawPayload(url=url, company="snowflake", source_id="snowflake-docs",
                   content=body, content_type="text/markdown", final_url=url,
                   include_paths=["/en/"]),
        "snowflake_md",
    )
    assert quality.ok, quality
    assert record.title == "custom_classifier!DELETE_CATEGORY"
    assert "className" not in record.markdown
    assert "\\<budget_name\\>" in record.markdown


def test_entity_escaped_decor_in_link_labels_is_dropped_but_placeholders_kept():
    """REGRESSION: 8 pages entity-escape the same heading decor inside link labels;
    BeautifulSoup decoded the entities, so a label inside an island came back out as
    real `<code>` tags. Entity-escaped placeholders are content."""
    body = (b"# Methods\n\nCall\n"
            b"[&lt;code className=\"samp\"&gt;&lt;em&gt;custom_classifier&lt;/em&gt;"
            b"&lt;/code&gt;!ADD_REGEX](/en/sql-reference/add-regex) first.\n\n"
            b"Set &lt;budget_name&gt; before you begin.\n\n" + b"x" * 300)
    url = "https://docs.snowflake.com/en/sql-reference/methods.md"
    record, quality = extract_payload(
        RawPayload(url=url, company="snowflake", source_id="snowflake-docs",
                   content=body, content_type="text/markdown", final_url=url,
                   include_paths=["/en/"]),
        "snowflake_md",
    )
    assert quality.ok, quality
    assert "className" not in record.markdown
    assert "[custom_classifier!ADD_REGEX](https://docs.snowflake.com/en/sql-reference/add-regex)" in record.markdown
    assert "&lt;budget_name&gt;" in record.markdown


# --- ms_learn extractor (docs/ms-learn-extractor-plan.md) -------------------

from scraper.extract.ms_learn import _category, _ms_code_language, _promote_ms_admonitions

MS_INCLUDE_PATHS = [
    "/en-us/copilot/",
    "/en-us/microsoft-copilot-studio/",
    "/en-us/microsoft-sales-copilot/",
    "/en-us/microsoft-365/copilot/",
]

MS_HTML = """
<html><head>
<title>Prompting in Microsoft Security Copilot | Microsoft Learn</title>
<meta property="og:title" content="Prompting Tips - Microsoft Security Copilot"/>
<meta name="description" content="Learn how to write effective prompts."/>
<meta property="og:description" content="Learn how to write effective prompts."/>
<meta property="og:url" content="https://learn.microsoft.com/en-us/copilot/security/prompting-tips"/>
<meta name="ms.date" content="2026-06-01T00:00:00Z"/>
<meta name="ms.author" content="macapara"/>
</head><body>
<main id="main" role="main" class="layout-body-main " data-bi-name="content" lang="en-us" dir="ltr">
  <div id="article-header" class="background-color-body">Skip to main content</div>
  <div aria-label="Action Panel" class="action-panel" id="action-panel" role="region" tabindex="-1"></div>
  <div class="content">
    <h1>Prompting in Microsoft Security Copilot</h1>
  </div>
  <div id="article-metadata" class="page-metadata-container">
    <button data-bi-name="feedback">Feedback</button>
  </div>
  <nav id="center-doc-outline" class="doc-outline">
    <ul><li><a href="#tips">Tips</a></li></ul>
  </nav>
  <div class="content">
    <p>Once you're all set up, here are some tips for writing effective prompts. %s</p>
    <div class="NOTE"><p>Note</p><p>Prompts work best when they are specific.</p></div>
    <div class="TIP"><p>Tip</p><p>Try asking follow-up questions.</p></div>
    <div class="tabGroup" id="tabgroup_1">
      <ul role="tablist">
        <li><a aria-selected="true" data-tab="webApp" href="#tabpanel_1_webApp">Web app</a></li>
        <li><a data-tab="teamsApp" href="#tabpanel_1_teamsApp">Teams app</a></li>
      </ul>
      <section data-tab="webApp" id="tabpanel_1_webApp" role="tabpanel">
        <p>Visible web app instructions.</p>
      </section>
      <section data-tab="teamsApp" id="tabpanel_1_teamsApp" role="tabpanel" aria-hidden="true" hidden="hidden">
        <p>Hidden Teams app instructions that must not appear.</p>
      </section>
    </div>
    <pre><code class="lang-C#">public void InitiateHandoff() { }</code></pre>
    <p>See <a href="using-promptbooks" data-linktype="relative-path">promptbooks</a> for more.</p>
    <img src="media/prompt-example.png" alt="A prompt example" data-linktype="relative-path"/>
  </div>
  <section id="site-user-feedback-footer" data-bi-name="site-feedback-section">
    <h2 id="ms--feedback">Feedback</h2>
    <p>Was this page helpful?</p>
  </section>
</main>
</body></html>
""" % ("filler " * 40)


@pytest.fixture
def ms():
    url = "https://learn.microsoft.com/en-us/copilot/security/prompting-tips"
    return extract_payload(
        RawPayload(url=url, company="microsoft", source_id="microsoft-copilot-docs",
                   content=MS_HTML.encode(), content_type="text/html", final_url=url,
                   include_paths=MS_INCLUDE_PATHS),
        "ms_learn",
    )


def test_ms_learn_extraction_passes_the_quality_gate(ms):
    _record, quality = ms
    assert quality.ok, quality


def test_title_comes_from_h1_not_og_title(ms):
    """REGRESSION: og:title disagrees with h1 on 67% of pages here (SEO rewrites, not
    truncation) — the opposite of docusaurus.py's choice."""
    assert ms[0].title == "Prompting in Microsoft Security Copilot"


def test_a_normal_page_does_not_duplicate_its_title(ms):
    """Must-not-regress: the title-only div is a SIBLING of the body div here, not its
    ancestor, so a future refactor that includes it in the body would duplicate the
    heading — a failure mode docusaurus.py's own single-content-root shape can't have."""
    md = ms[0].markdown
    assert md.startswith("# Prompting in Microsoft Security Copilot")
    assert md.count("# Prompting in Microsoft Security Copilot") == 1


def test_ms_learn_metadata_is_captured(ms):
    record = ms[0]
    assert record.description == "Learn how to write effective prompts."
    assert record.updated_date == date(2026, 6, 1)
    assert record.canonical_url == "https://learn.microsoft.com/en-us/copilot/security/prompting-tips"
    assert record.category == "security"


def test_breadcrumbs_are_never_synthesized(ms):
    """<bread-crumbs> is empty at fetch time — must not be backfilled from the URL."""
    assert ms[0].breadcrumbs == []


def test_ms_learn_chrome_is_excluded_from_the_body(ms):
    md = ms[0].markdown
    assert "Skip to main content" not in md
    assert "Was this page helpful" not in md
    assert "(#tips)" not in md


def test_hidden_tabpanel_text_does_not_survive(ms):
    """REGRESSION: a 6-way platform tab on one real page would blow up 609,136 to
    221,225 chars if every panel were kept — non-default panels ship server-rendered
    `aria-hidden="true" hidden="hidden"`, already caught by the generic strip rules."""
    md = ms[0].markdown
    assert "Visible web app instructions." in md
    assert "Hidden Teams app instructions" not in md


def test_ms_learn_admonitions_promote_to_labelled_blockquotes(ms):
    md = ms[0].markdown
    assert "> **Note:**" in md
    assert "> **Tip:**" in md
    assert 'class="NOTE"' not in md


def test_lang_c_sharp_code_fence_end_to_end(ms):
    md = ms[0].markdown
    assert "```C#\npublic void InitiateHandoff() { }\n```" in md
    assert ms[0].code_languages == ["C#"]


def test_relative_link_and_image_are_absolutised(ms):
    md = ms[0].markdown
    assert "(https://learn.microsoft.com/en-us/copilot/security/using-promptbooks)" in md
    assert "https://learn.microsoft.com/en-us/copilot/security/media/prompt-example.png" in md


# --- content selection: FAQ nesting, hub pages, docset roots ----------------

FAQ_HTML = """
<html><head>
<meta property="og:url" content="https://learn.microsoft.com/en-us/copilot/copilot-business-faq"/>
<meta name="description" content="Frequently asked questions."/>
</head><body>
<main id="main">
  <div class="content"><h1>Copilot Business FAQ</h1></div>
  <div class="content"><article id="faq">
    <div class="content margin-top-xs"><p>Intro to the FAQ. %s</p></div>
    <section id="faq-content-container">
      <h3 id="q1">What is included?</h3>
      <div class="content"><p>UNIQUE_ANSWER_ONE describes what is included.</p></div>
      <h3 id="q2">How do I cancel?</h3>
      <div class="content"><p>UNIQUE_ANSWER_TWO describes cancellation.</p></div>
    </section>
  </article></div>
</main>
</body></html>
""" % ("filler " * 40)


def test_faq_nested_content_divs_are_not_duplicated():
    """REGRESSION: 10 FAQ pages nest a div.content per Q&A answer inside the real body
    div. Converting every match separately (instead of filtering to top-level first)
    duplicated every answer — measured 10,408 vs the correct 5,903 chars on one page."""
    url = "https://learn.microsoft.com/en-us/copilot/copilot-business-faq"
    record, quality = extract_payload(
        RawPayload(url=url, company="microsoft", source_id="microsoft-copilot-docs",
                   content=FAQ_HTML.encode(), content_type="text/html", final_url=url,
                   include_paths=MS_INCLUDE_PATHS),
        "ms_learn",
    )
    assert quality.ok, quality
    assert record.markdown.count("UNIQUE_ANSWER_ONE") == 1
    assert record.markdown.count("UNIQUE_ANSWER_TWO") == 1
    assert record.markdown.count("# Copilot Business FAQ") == 1


HUB_HTML = """
<html><head>
<meta property="og:url" content="https://learn.microsoft.com/en-us/copilot/finance/index"/>
<meta name="description" content="Finance hub."/>
</head><body>
<main id="main">
  <div class="content">
    <section id="landing-head"><h1>Copilot for Finance</h1><p>Overview of finance scenarios. %s</p></section>
    <section id="landing-content"><h2>Get started</h2><p>Links to finance articles live here.</p></section>
  </div>
</main>
</body></html>
""" % ("filler " * 40)


def test_hub_page_with_one_content_div_keeps_everything():
    """The 8-page card-grid hub template: exactly 1 top-level div.content, and the
    whole div IS the body — nothing to drop."""
    url = "https://learn.microsoft.com/en-us/copilot/finance/index"
    record, quality = extract_payload(
        RawPayload(url=url, company="microsoft", source_id="microsoft-copilot-docs",
                   content=HUB_HTML.encode(), content_type="text/html", final_url=url,
                   include_paths=MS_INCLUDE_PATHS),
        "ms_learn",
    )
    assert quality.ok, quality
    assert record.title == "Copilot for Finance"
    assert "Overview of finance scenarios" in record.markdown
    assert "Links to finance articles" in record.markdown


ROOT_HUB_HTML = """
<html><head>
<meta property="og:url" content="https://learn.microsoft.com/en-us/microsoft-copilot-studio/"/>
</head><body>
<main id="main">
<h1>Microsoft Copilot Studio documentation</h1>
<div id="ms--hub-page-content"><p>Explore Copilot Studio guides and tutorials. %s</p></div>
</main>
</body></html>
""" % ("filler " * 40)


def test_docset_root_falls_back_to_hub_page_content():
    """3 of the 4 zero-div.content docset roots use this id."""
    url = "https://learn.microsoft.com/en-us/microsoft-copilot-studio/"
    record, quality = extract_payload(
        RawPayload(url=url, company="microsoft", source_id="microsoft-copilot-docs",
                   content=ROOT_HUB_HTML.encode(), content_type="text/html", final_url=url,
                   include_paths=MS_INCLUDE_PATHS),
        "ms_learn",
    )
    assert quality.ok, quality
    assert record.title == "Microsoft Copilot Studio documentation"
    assert "Explore Copilot Studio guides" in record.markdown
    assert record.category == "index"


ROOT_MAINCOL_HTML = """
<html><head>
<meta property="og:url" content="https://learn.microsoft.com/en-us/copilot/"/>
</head><body>
<main id="main">
<h1>Microsoft Copilot documentation</h1>
<div data-main-column="">
  <div class="hero"><p>Welcome to Microsoft Copilot documentation. %s</p></div>
</div>
<div class="unexpected-sibling"><p>SHOULD_NOT_APPEAR_IF_DATA_MAIN_COLUMN_USED</p></div>
</main>
</body></html>
""" % ("filler " * 40)


def test_docset_root_falls_back_to_data_main_column_when_hub_id_absent():
    """The en-us/copilot/index.html shape specifically: #ms--hub-page-content is
    absent, so this exercises the fallback chain's SECOND link, not its first or its
    bare-`<main>` third. A sibling outside `[data-main-column]` proves which one fired:
    falling through to bare `<main>` would pull it in too."""
    url = "https://learn.microsoft.com/en-us/copilot/"
    record, quality = extract_payload(
        RawPayload(url=url, company="microsoft", source_id="microsoft-copilot-docs",
                   content=ROOT_MAINCOL_HTML.encode(), content_type="text/html", final_url=url,
                   include_paths=MS_INCLUDE_PATHS),
        "ms_learn",
    )
    assert quality.ok, quality
    assert "Welcome to Microsoft Copilot documentation" in record.markdown
    assert "SHOULD_NOT_APPEAR_IF_DATA_MAIN_COLUMN_USED" not in record.markdown


# --- admonitions, unit-tested directly on the DOM transform -----------------

def test_all_five_admonition_kinds_are_promoted_with_a_labelled_blockquote():
    for cls, label in [("NOTE", "Note"), ("TIP", "Tip"), ("WARNING", "Warning"),
                        ("IMPORTANT", "Important"), ("CAUTION", "Caution")]:
        soup = soupify(f'<div><div class="{cls}"><p>{label}</p><p>Body text.</p></div></div>')
        _promote_ms_admonitions(soup.div)
        blockquote = soup.select_one("blockquote")
        assert blockquote is not None, cls
        assert blockquote.get_text(" ", strip=True) == f"{label}: Body text."
        assert soup.select_one(f"div.{cls}") is None


# --- code language: `lang-X`, not `language-X` ------------------------------

def test_lang_c_sharp_survives_the_hash_character():
    """REGRESSION: html.code_language's regex is `language-` only and excludes `#`/`.`
    from its charset — both wrong for MS Learn, which would otherwise emit every one
    of 336 code-bearing pages with an unlabelled fence."""
    assert _ms_code_language(soupify('<pre><code class="lang-C#">x</code></pre>').pre) == "C#"


def test_output_and_console_and_plain_variants_are_treated_as_no_language():
    for cls in ("lang-output", "lang-console", "lang-plain", "lang-txt",
                "lang-text", "lang-none", "lang-plaintext"):
        assert _ms_code_language(soupify(f'<pre><code class="{cls}">x</code></pre>').pre) == ""


def test_ms_learn_code_blocks_keep_their_newlines():
    """Unlike Docusaurus's per-line spans, MS Learn stores real multi-line text inside
    <code> directly — code_text()'s plain-text fallback branch must be exercised as-is,
    not fed per-line spans it would need to rejoin."""
    html = '<pre><code class="lang-python">import os\nprint(os.getcwd())</code></pre>'
    assert code_text(soupify(html).pre) == "import os\nprint(os.getcwd())"


# --- category: flat docsets get a per-docset catch-all ----------------------

def test_a_real_subdirectory_page_gets_its_directory_category():
    url = "https://learn.microsoft.com/en-us/microsoft-copilot-studio/agents-experience/build-first-agent"
    assert _category(url, MS_INCLUDE_PATHS) == "agents-experience"


def test_a_flat_studio_page_gets_the_docset_catchall_category():
    url = "https://learn.microsoft.com/en-us/microsoft-copilot-studio/voice-test"
    assert _category(url, MS_INCLUDE_PATHS) == "microsoft-copilot-studio"


def test_the_bare_subdirectory_index_page_keeps_its_subdirectory_category():
    """REGRESSION found during design: a real page in the sitemap dump,
    /en-us/microsoft-copilot-studio/guidance/, has exactly one path segment after the
    prefix — the same shape as a flat page — but must group with the other 171
    guidance/* pages rather than fall into the docset catch-all. Dispatch is on label
    membership in the known real-subdirectory set, not path-segment count."""
    url = "https://learn.microsoft.com/en-us/microsoft-copilot-studio/guidance/"
    assert _category(url, MS_INCLUDE_PATHS) == "guidance"


def test_sales_copilot_has_no_real_subdirectories_so_every_page_is_flat():
    url = "https://learn.microsoft.com/en-us/microsoft-sales-copilot/get-started"
    assert _category(url, MS_INCLUDE_PATHS) == "microsoft-sales-copilot"


def test_docset_root_is_still_the_index_category_not_the_catchall():
    url = "https://learn.microsoft.com/en-us/microsoft-copilot-studio/"
    assert _category(url, MS_INCLUDE_PATHS) == "index"


def test_copilot_categories_are_unaffected():
    """`copilot` has real subdirectory structure throughout (only 10/237 pages flat,
    covered 93% by its two real categories) and is not in the flat-docset map."""
    assert _category("https://learn.microsoft.com/en-us/copilot/security/x", MS_INCLUDE_PATHS) == "security"


def test_microsoft_365_copilot_real_subdirectory_pages_keep_their_category():
    url = "https://learn.microsoft.com/en-us/microsoft-365/copilot/employee-self-service/x"
    assert _category(url, MS_INCLUDE_PATHS) == "employee-self-service"


def test_microsoft_365_copilot_flat_pages_get_the_docset_catchall_category():
    """REGRESSION: this docset was called 'mostly organized into real subdirectories'
    by the initial characterization, which measured only that 15% of its pages were
    flat and judged that low enough to leave alone. The corpus validator's
    category_distribution check disagreed after the first full extraction (124/142
    microsoft categories held exactly one page) — 118 of those singletons were this
    docset's flat leaves, so it gets the same catch-all treatment as the other two."""
    url = "https://learn.microsoft.com/en-us/microsoft-365/copilot/wordexcelppt-agents"
    assert _category(url, MS_INCLUDE_PATHS) == "microsoft-365-copilot"
