# Snowflake extractor: converting the `.md` twins' HTML islands

> Adopted 2026-09-23. Figures are measured from the corpus and archive as they stood
> after the first Snowflake extraction (extract run 20260923T160405, validation
> 20260923T160255); re-measure before quoting them elsewhere.

## Context

`snowflake-docs` fetches `.md` twins from docs.snowflake.com through the
`markdown_endpoint` tier and extracts them with `passthrough_md`. The twins turned out
to be Sphinx-generated Markdown carrying heavy embedded JSX/HTML, which the first
validation pass surfaced as two failed invariants:

| | |
|---|---|
| pages fetched | 8,738 |
| rejected by the quality gate ("output still contains HTML markup") | 430 |
| accepted pages still tripping `html_markup` / `html_attributes` | 3,698 / 24 |
| `<td>` cells in the corpus | 166,506 in 2,155 files |
| definition lists (`<dl>`) | 14,386 in 3,314 files |
| `<blockquote>` wrapping a fenced code block | 3,396 in 1,717 files |
| files opening with the constant "Documentation Index" blockquote | 8,308 of 8,308 |

Those numbers say the markup is systemic, not incidental; they do not say the fetch was
wrong — the raw bytes are complete and archived, so this is an extract-stage fix and no
page is re-fetched (PLAN.md §7).

Shape facts the design rests on, measured rather than assumed:

* The "tables" have **no `<table>` element**: `<div className="colwidths-given">`
  directly contains `<colgroup>/<thead>/<tbody>`. No `colspan`/`rowspan` exists anywhere,
  so GFM pipe tables are always sufficient. **Cells contain Markdown** (`**bold**`,
  links, backticks).
* `<div className="colwidths-auto">` wraps an *already-valid pipe table* in 1,087 of
  1,090 occurrences — an unwrap, not a conversion. The 3 crossed class/content cases
  mean dispatch must follow content, never class.
* SQL/CLI placeholders (`<table\>`, `<budget_name\>` — 126 occurrences in 42 files —
  `<schema>.<table>`, `` `'<details>'` `` in inline code) look like tags and must
  survive byte-identical.

## Decision

**A new extractor, `snowflake_md`, is chosen** over extending `passthrough_md`.
Anthropic's gold path keeps its "does almost nothing" guarantee, and the registry
philosophy (no silent wrong parser) argues for an explicit per-shape extractor. For the
same reason the Anthropic MDX component pass is *omitted* here — Sphinx output contains
no uppercase components, and running someone else's converter over it is the exact
failure the registry docstring warns about.

`html.py` is deliberately **not modified**: editing it would churn the `docusaurus` and
`nextjs_article` body fingerprints, and the change feed would read that as our churn on
every Databricks page. The sidebar promotion gets a local twin of `promote_admonitions`
instead; parameterise the shared one when a third consumer appears.

Mechanics verified against the installed markdownify before writing any code:

* Islands must be parsed with `html.parser` — lxml (`html.soupify`) relocates or drops
  `tr`/`td` outside a `<table>`, and Snowflake has no `<table>`.
* markdownify's `process_text` collapses the blank lines inside text nodes; since
  Snowflake's `<dd>` and `<div>` bodies *are* Markdown, the converter overrides it to
  pass text through verbatim. That same override makes `colwidths-auto` unwrapping free.
* Fenced code is protected by sentinel substitution **before** island scanning, because
  fences live *inside* islands (`<dd>` holds fences; blockquotes wrap them) — splitting
  on fences first would tear islands apart.

## Components

### `src/scraper/extract/snowflake_md.py` — **new**

The extractor (`NAME="snowflake_md"`, `VERSION="1"`) plus the island machinery in one
module. Pipeline: strip the Documentation Index blockquote (before `with_title_heading`,
which also fixes the duplicate H1) → `collapse_blank_lines` → title/canonical exactly as
`passthrough_md` → **island conversion** → `collapse_blank_lines` →
`passthrough_md.absolutise_links` → `with_title_heading`.

Island pass: protect fences with `ZQFENCE{i}QZ` sentinels; skip openers inside inline
code (`mdx.INLINE_CODE`); scan an **allowlist of observed tags only** (block:
`div dl blockquote details aside figure p`; inline: `a em strong code span sup sub`;
void: `img br` — `table` deliberately absent), opener regex with a `(?=[\s/>])` guard
and a `\`-free attrs charset so escaped placeholders cannot match; close via
`mdx._find_close` (nesting-aware; cross-module use of private helpers is precedented);
an unclosed island emits its opener verbatim and never eats the page. Each island:
JSX-normalise (`{' '}` → space, `className=` → `class=` inside tag spans,
`style={{…}}` deleted) → `BeautifulSoup(src, "html.parser")` → strip comments → promote
sidebars → `html.absolutise_urls` → `SnowflakeConverter`.

`SnowflakeConverter(DocsConverter)`: verbatim `process_text`; `convert_dt` →
`**term**` lead-in (the house LABELLED pattern); `convert_dd` unindented so fence
sentinels stay at column 0; `convert_td/th` collapse cell whitespace and escape `|`;
`convert_blockquote` unwraps when a fence sentinel is inside, quotes otherwise;
`convert_span` → `*…*` for `emph`, bare text otherwise; `convert_summary` → bold.
Unknown-class divs unwrap to their content — a documented deviation from "unrecognised
survives verbatim", because a surviving div fails the validator, a div is always layout,
and the *content* survives verbatim.

### Wiring

| file | change |
|---|---|
| `src/scraper/config.py` | `"snowflake_md"` joins the `Extractor` Literal |
| `src/scraper/extract/registry.py` | import + `EXTRACTORS` + `VERSIONS` entries |
| `config/sources.yaml` | `snowflake-docs` → `extractor: snowflake_md`; comment refreshed |
| `tests/test_extract.py` | one fixture carrying every measured defect + a test section |

Fingerprints follow the import graph automatically (`registry._project_modules`);
nothing else in the codebase switches on an extractor name.

## Tests

Properties, each mirroring a measured corpus shape:

* the output passes the quality gate and matches none of the validator's own `LEAKS`
  regexes outside code — the strongest single assertion;
* the Documentation Index header is stripped and the title appears exactly once;
* a JSX table becomes a pipe table with its Markdown cells intact and literal `|`
  escaped; a `colwidths-auto` pipe table survives **byte-identical**; the crossed
  class/content case converts (dispatch is on content, never class);
* a fence inside `<dd>` stays at column 0 and balanced; a blockquote around a fence is
  unwrapped while a blockquote around prose still quotes;
* sidebars become the house `> **Label:**` admonition;
* must **not** fire: `<table\>`, `<budget_name\>`, `<schema>.<table>`, a
  `<div className=…>` inside a fence, `'<details>'` in inline code — all byte-identical;
* no residue: `className=`, `style={{`, `{' '}`, `ZQFENCE` absent from output;
* footnote asides flatten, bare `<a id>` anchors vanish, `[](#label-…)` is left alone,
  `%sncshort%` survives verbatim (both deferred by design);
* canonical URL and category drop the `.md` fetch suffix.

## Verification

```bash
uv run pytest -q
uv run python scripts/extract.py --source snowflake-docs --force   # 8,738 pages, expect quality_failed 0
uv run python scripts/validate.py                                  # html_markup + html_attributes clean
grep -rln 'className=' data/snowflake | wc -l                      # 0
grep -rl  'ZQFENCE'    data/snowflake | wc -l                      # 0
```

Other companies' files must be byte-identical (`html.py` untouched). The extractor
switch re-extracts all 8,738 Snowflake pages and shows as churn in the change feed —
expected, baselined by the 2026-09-23 snapshot. Any page still failing the gate
afterwards holds a shape outside the measured inventory: inspect it, extend the
allowlist, bump `VERSION`, re-run — re-extraction is free by design.

## Deferred, deliberately

Each checked against both the gate (`base._looks_like_markup`) and the validator's
`LEAKS` patterns: none trips either.

* **`[](#label-…)` empty-link labels** (17,137 in 4,625 files) — the label lives on the
  *target* page, and an extractor is a pure function of one payload. Revisit as a
  corpus-level post-pass if retrieval users report dead anchors.
* **`%sncshort%` template variables** (6,563 in 1,234 files) — not HTML; needs
  Snowflake's Sphinx substitution map. Revisit if the map is obtained.
* **Fences inside `<td>`, `colspan`/`rowspan`** — zero measured occurrences. Revisit on
  table-conversion errors after a future re-fetch.
* **The 12 non-Snowflake files tripping `html_markup`** (10 Databricks, 2 Anthropic) —
  a separate, pre-existing issue.

## Outcome (2026-09-23)

Executed same day, versions v1→v6. Final state: **21 validation checks pass, 0 fail**;
8,723 corpus files written; `html_markup`, `html_attributes`, `code_fences_closed`,
`opens_with_its_title` and idempotency all clean; zero `className=`/sentinel residue
outside code; 513 tests pass.

**Where this plan was wrong**, and what the archive said instead:

* "Fences inside `<td>`: zero measured occurrences" measured the *corpus* — which was
  missing exactly the 430 pages the gate had rejected, where ~20 such fences lived. The
  deferral became v2: tables holding fenced code explode into labelled blocks.
* Masking inline code with `mdx.INLINE_CODE` as-is was too eager: it is DOTALL, so a
  stray prose backtick paired with a distant one and masked nine real islands on
  `data-types-datetime`. v3 ignores "code spans" crossing a blank line, which CommonMark
  forbids anyway.
* Three twin-generator artifacts outside the inventory surfaced only on re-extraction:
  a leaked page-filter script on `openflow/version-history` (v4, stripped behind a
  70%-JS-density guard), backslash-escaped decor tags on 20 heading lines (v5), and the
  same decor entity-escaped inside 68 link labels on 8 pages — where BeautifulSoup
  *decoding* the entities inside islands had turned them into real tags (v6).

**Known residue, accepted**: 15 pages have no `.md` twin (the `markdown_endpoint->http`
fallback archived their Next.js HTML — `/en/`, the Snowpark/CLI/openflow hub pages).
`snowflake_md` correctly refuses them, so they sit at `quality_failed`, out of the
corpus. Revisit trigger: if the hubs matter to retrieval, they need a small
`snowflake_html` extractor over the archived HTML; their raw bytes are already on disk.

## See also

* `docs/validation-plan.md` — the invariants this work answers to.
* `PLAN.md §7` — the two-stage design that makes the re-extraction free.
