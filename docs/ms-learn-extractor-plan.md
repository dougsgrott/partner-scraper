# Microsoft Learn extractor: no clean content hook, and a flat-docset category split

> Adopted 2026-09-23. Figures are measured from the archived 1,674-page corpus as it
> stood that day; re-measure before quoting them elsewhere.

## Context

`microsoft-copilot-docs` fetches raw HTML from learn.microsoft.com — no `.md` twin
exists (confirmed 404) — for 1,674 Copilot pages across four docsets: `copilot`=237,
`microsoft-365/copilot`=764, `microsoft-copilot-studio`=561, `microsoft-sales-copilot`=112.
`extractor:` was deliberately left at `generic` (unimplemented; extraction fully
deferred) until this pass. This document records what the archive actually looks like
and the decisions that follow from it.

## Content has no single clean hook

Unlike Docusaurus's `.theme-doc-markdown`, MS Learn gives no one selector that unambiguously
*is* the article body. Inside `<main id="main">` (present 1,674/1,674), the content sits in
`div.content`, but:

| Shape | Pages | Handling |
|---|---|---|
| 2 top-level `div.content` | 1,662 | `[0]` wraps only the `<h1>`; `[1]` is the body — take `[1]` |
| 1 top-level `div.content` | 8 | Card-grid hub template (`#landing-head`/`#landing-content`) — the whole div IS the body |
| 0 `div.content` | 4 | The four docset roots — fall back to `#ms--hub-page-content` or `[data-main-column]` or `<main>` itself |

"Top-level" matters: 10 FAQ pages nest a `div.content` per Q&A answer *inside* the body
div. Converting every `div.content` match separately, rather than filtering to top-level
matches first and indexing into that filtered list, duplicates every answer — measured
directly on one such page: 10,408 characters of output versus the correct 5,903.

The title (`<h1>`, never hydration-fragmented on this site) has to be read from `<main>`
as a whole, before the body is selected: in the 1,662-page case it lives in the sibling
div the body selection discards, not inside the body itself. `og:title` disagrees with
`<h1>` on 67% of pages — genuine SEO rewrites, not truncations — so it is not preferred
here, unlike `docusaurus.py`'s choice for Databricks.

## Two shared functions needed local twins, not edits

- **Code language**: MS Learn uses `<pre><code class="lang-X">` (`lang-`, not
  Docusaurus's `language-`), and the language token can contain `#`/`.` (`lang-C#`).
  `html.code_language`'s regex matches none of it. A local `_ms_code_language` uses the
  right prefix and a widened charset, case-folding only for the empty-language check.
- **Admonitions**: `<div class="NOTE">/<TIP>/<WARNING>/<IMPORTANT>/<CAUTION>` with the
  label as the literal text of the first child `<p>` — `html.promote_admonitions`'s
  Docusaurus selectors and label-extraction logic match nothing here.

Both live in `src/scraper/extract/ms_learn.py`; `html.py` is untouched, so every other
extractor's fingerprint stays byte-identical (this is a first extraction for this
source, not churn on top of an existing one). Same isolation principle
`snowflake_md.py` established for `_promote_sidebars`. `html.to_markdown()` hardcodes
`DocsConverter` with no way to inject a different converter, so `ms_learn.py`
instantiates its own `MsLearnConverter` directly instead, again mirroring
`snowflake_md.py`.

## Two docsets have no real taxonomy to categorize by

`microsoft-copilot-studio` is 59% flat pages (332/561, with only `agents-experience/`,
`workflows-experience/`, `guidance/` as real subdirectories — 229 pages); `microsoft-sales-copilot`
is 100% flat (112/112). The shared `category_for` would give every flat page its own
one-off category — not a taxonomy.

**Decision**: flat pages in these two docsets get the docset's own name as a catch-all
category; pages under a real subdirectory keep their normal category. Dispatch is on
**label membership in the known real-subdirectory set**, not path-segment count — a
bare section-index page, `/en-us/microsoft-copilot-studio/guidance/`, has exactly one
path segment after the prefix, the same shape as a truly flat page, and a segment-count
rule would have misfiled it away from the other 171 `guidance/*` pages it belongs with.

## Deferred, deliberately

| Item | Reason | Revisit trigger |
|---|---|---|
| List-embedded code fence false positive (3 pages, 0.18%) | A real code sample inside a numbered `<li>` step gets indented by markdownify's list rendering; `base.py`'s `^`-anchored `_FENCED` regex then fails to exclude it from the markup scan. Fixing it means editing shared `base.py`, churning every extractor's fingerprint for 3 pages. Raw bytes stay archived — free retry once fixed. | List-embedded code becomes common, or a corpus-wide `base.py` churn is judged acceptable. |
| Iframe video placeholders | No measured corruption; markdownify's default empty output is acceptable. | A sample shows placeholder junk leaking into body text. |
| "Applies to" plan/tier badges | Pass through as plain, accurate text already. | A sample shows markup soup leaking as literal HTML. |
| `<details>`/`<summary>` sections | Rare (2/1,674); default flattening is readable. | A sample shows content silently dropped. |
| Parameterising `html.py` for this site's shapes | Would churn Databricks/Anthropic-cookbook fingerprints for zero benefit to them. | A third company needs the same `lang-X` or literal-class-text admonition shape. |

## Verification

```bash
uv run pytest tests/test_extract.py -q
uv run python scripts/extract.py --source microsoft-copilot-docs --force -v
uv run python scripts/validate.py
git diff --stat -- src/scraper/extract/html.py src/scraper/category.py src/scraper/extract/base.py \
                    src/scraper/extract/docusaurus.py src/scraper/extract/nextjs_article.py \
                    src/scraper/extract/snowflake_md.py   # must be empty
```

Expected shape: `candidates 1674`, `written 1671`, `quality_failed 3` (the one deferred
gate false positive above), `errors 0`.

## See also

* `docs/snowflake-extractor-plan.md` — the isolation pattern (local twins over shared-code
  edits) this plan follows.
* `docs/validation-plan.md` — the invariants this work answers to.
