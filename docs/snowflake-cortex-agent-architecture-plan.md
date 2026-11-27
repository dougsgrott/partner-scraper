# Plan: one Cortex agent for three related projects? Alternatives and trade-offs

## Context

You are building a Snowflake Cortex chatbot that answers analytics and text-to-SQL questions for three projects. The
projects are different, but they come from the same business department and share a lot of underlying data. The default
idea is **one agent with one semantic view**, which only works if the projects' rules never contradict each other. This
plan lists the other architectures Snowflake supports today, gives the pros and cons of each, and describes how to
choose between them **by measuring**, not by assuming.

**Sources.** Every claim below cites the Snowflake docs corpus that this repo has already scraped (`data/snowflake/`,
extracted 2026-09-23). Paths are relative to `data/snowflake/`. The docs are two months older than today (2026-11-22),
so re-check anything marked *Preview* before relying on it.

### Platform facts that shape every option

1. **Use Cortex Agents, not standalone Cortex Analyst.** As of 2026-08-28, Snowflake recommends moving from Cortex Analyst
   to Cortex Agents. Semantic views and verified queries carry over unchanged.
   (`release-notes/en-release-notes-2026-other-2026-08-28-cortex-analyst-transition-cortex-agents.md`)
   Since 2026-04-13, agents generate SQL directly from semantic-view tools; the response block type is
   `system_execute_sql`. (`release-notes/…2026-04-13-cortex-agents-agentic-analyst.md`)
2. **Size guidance.** There is no hard limit on a semantic view's size. Above roughly **100k tokens**, the agent may
   *prune* the view to fit its context, which adds latency and can lower answer quality.
   (`user-guide/en-user-guide-views-semantic-best-practices-modeling.md` §Scope)
3. **One view or several, per Snowflake's own guidance** (same file):
   - **Prefer one view** when the tables are densely connected and often joined, and they belong to one business domain.
   - **Prefer several views** when the domains are distinct and don't need joins, or when different user groups need
     different views of the data.
   - **Caveats for several views:** the agent picks one view per question. Very similar descriptions lower the accuracy of
     that choice ("split by use case, not by similarity"). **The agent never joins across separate views.** Choosing a
     view adds a few seconds of reranking.
4. **Per-view instructions.** `AI_SQL_GENERATION` and `AI_QUESTION_CATEGORIZATION` attach custom instructions to a single
   semantic view. (`release-notes/…2026-01-12-semantic-views-custom-instructions.md`)
5. **Query-time parameters.** Semantic-view **variables** parameterize facts, dimensions and metrics when the query runs
   (GA 2026-06-26). **Entity filters** (`LABELS = (FILTER)`) define named boolean filters (GA 2026-05-05).
6. **Data scoping.** Agent **multi-tenancy**: `agent:run` can set immutable session attributes, which row access policies
   then read to filter rows. (`user-guide/en-user-guide-snowflake-cortex-cortex-agents-multi-tenancy.md`)
7. **Tool access by role.** With `orchestration.tool_not_accessible: accept` (the default), a single agent runs with only
   the tools the caller's role can access. Snowflake states that you don't need a separate agent per privilege class.
   (`user-guide/en-user-guide-snowflake-cortex-cortex-agents-inaccessible-tool-handling.md`)
8. **Agent toolsets.** One agent can inherit another agent's tools at run time (`type: agent_toolset`). If both define a
   tool with the same name, the calling agent's definition wins. Nesting is limited to 5 levels and 25 agents. A
   reference the caller can't access is **silently skipped**.
   (`user-guide/en-user-guide-snowflake-cortex-cortex-agents-toolsets.md`)
9. **Semantic-view composition (`IMPORTS`).** The `SEMANTIC_VIEW_IMPORTS` account-usage view records semantic views that
   "use the IMPORTS clause to compose with another semantic view". The CREATE SEMANTIC VIEW reference in the corpus does
   not document this clause yet, so treat it as **emerging or unverified**.
   (`sql-reference/en-sql-reference-account-usage-semantic-view-imports.md`)
10. **Default role, not current role.** Agents resolve permissions from the **caller's default role**, not the role
    active in the session. (`user-guide/en-user-guide-snowflake-cortex-cortex-agents-setup.md`)

---

## The alternatives

### A. One agent, one unified semantic view (your baseline)
All three projects go into one semantic view. Differences between projects live in descriptions, custom instructions,
and possibly a `project` dimension or entity filter.

| Pros | Cons |
|---|---|
| Only option that answers **cross-project questions** in one SQL query, because views can't be joined (fact 3) | Breaks as soon as one term means two things (e.g. "active customer" defined per project). Those conflicts become prompt hacks |
| One place for each definition, so nothing drifts | Larger view: risk of pruning past about 100k tokens (fact 2) |
| Simplest RBAC, deployment and evaluation | Every change affects all three projects, so all three must be regression-tested |
| Matches Snowflake's "densely connected, one domain" case | One custom-instruction block has to serve every project |
| No routing step, so no routing errors and no rerank latency | Per-project access control needs row access policies, not separate objects |

**Variant A′: add runtime project context.** Pass `project` as an immutable session attribute (fact 6) or a view variable
(fact 5). Row access policies or metric parameters then adjust to the project. This keeps A's simplicity and handles
"same metric, different filter" conflicts. It cannot handle "same name, different meaning".

### B. One agent, one semantic view per project (agent routes)
Three views, each added to one agent as its own tool. The agent picks a view per question.

| Pros | Cons |
|---|---|
| Each project's rules are isolated, so conflicts are impossible by construction | **Your projects are similar, which is the exact case Snowflake warns against.** Similar descriptions lower routing accuracy (fact 3) |
| Smaller views, so no pruning | Shared tables and metrics are **duplicated** three times and will drift |
| Per-view RBAC plus `tool_not_accessible` hides other projects' tools (fact 7) | No cross-project answers (no joins across views) |
| Teams can release independently | A few seconds of reranking on every question |

### C. One agent, a shared core view plus per-project extension views (layered)
One view holds the shared data and the agreed definitions. Each project adds a small view for only what differs.
Composition happens through `IMPORTS` if it becomes available (fact 9); otherwise through duplication generated from a
single source (see "shared-definition tooling" below).

| Pros | Cons |
|---|---|
| Follows the real shape of your data: big shared core, small deltas | Routing between "core" and "project X" is ambiguous whenever a question touches both |
| Core definitions are defined once; deltas are clearly distinct, which helps routing | Without `IMPORTS`, extension views must re-declare core tables, which brings back duplication |
| Cross-project questions over the shared data work through the core view | Most moving parts of any single-agent option |
| | `IMPORTS` is undocumented, so don't build on it until it's GA |

### D. One agent per project (three agents), with shared definitions built from one source
Each project gets its own agent and semantic view(s). Users choose the agent (for example in Snowflake Intelligence),
or the app chooses it.

| Pros | Cons |
|---|---|
| Strongest isolation: per-project instructions, model choice, budgets, evaluations and versioning | Three objects to deploy, monitor and evaluate |
| No routing inside an agent. The user's choice of agent *is* the routing | Users with access to several projects must switch agents, and cross-project questions have no home |
| Resource budgets and usage history separate per project | Shared definitions drift unless they are generated from one source |
| Clean access control: `USAGE` on each agent per role | Agents with only semantic-view, search and function tools can be shared through listings. Skills, procedures and MCP tools can't be (`…cortex-agents-sharing.md`) |

### E. Thin per-project agents plus a shared "toolkit" agent (agent toolsets)
A toolkit agent holds the shared tools (core semantic view, shared search services). Each project agent references the
toolkit through `agent_toolset` (fact 8) and adds its own tools and instructions. A project agent can override a shared
tool locally by giving its own tool the same name.

| Pros | Cons |
|---|---|
| Shared tools are defined once, with per-project overrides, so "same name, different meaning" has a supported answer | The per-project agents in D are still needed, so there are still multiple agents |
| Per-project instructions without duplicating tools | **A missing USAGE grant drops the toolset silently.** That failure is easy to miss, so evaluations must check for it |
| Composes with RBAC: each project's role gets USAGE only on what it needs | Overrides swap whole tools, not single metrics. The override is a full semantic view |
| | Newer feature with less field experience. Check whether it is GA |

### F. External router in front of the agents (custom app)
Your own app classifies each question, or reads the user's project context, then calls `agent:run` on the right agent
(D or E). It can also fan out to several agents for cross-project questions and merge the answers.

| Pros | Cons |
|---|---|
| Deterministic routing when the project is known from context (URL, user, workspace) | You build and run the code: routing logic, merging, threads, auth |
| The only option that can answer cross-project questions from **separate** views (fan out, then merge) | Merging numbers outside SQL is error-prone and ungoverned |
| Full control of UX and logging | Loses the built-in Snowflake Intelligence experience unless that UI is kept alongside |

### Shared-definition tooling (applies to B, C, D and E)
Whichever split you choose, avoid hand-copying shared definitions. Generate each view's YAML from one template repo:
use `SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML` or `CREATE OR ALTER SEMANTIC VIEW` (2026-05-04), and keep the template in
**Semantic Studio**'s Git-backed authoring (Preview, 2026-08-26). This turns "duplication" into "generated copies" and
removes most of the drift cost from B and D.

---

## Investigation plan (measure, then decide)

**Step 1: Overlap and conflict inventory** (about 1–2 days, no Snowflake build needed)
- Build a matrix of tables × projects and metrics/dimensions × projects. Tag each row as *shared-identical*,
  *shared-but-differs*, or *project-only*.
- Keep a **conflict register**. For each *shared-but-differs* row, classify the difference as:
  - (a) same meaning, different filter: solvable with variables or row access policies, so A′ works
  - (b) same name, different meaning: needs a split or renaming
  - (c) different grain or join path: relationship `USING` paths (Preview) may help
- Ask the department whether the three projects can agree on canonical names for type-(b) conflicts. Renaming is often
  cheaper than splitting the architecture.

**Step 2: Access and audience requirements**
- Do any users belong to only one project? Must project data be hidden across projects (governance), or is it only
  irrelevant (UX)?
- Are cross-project questions a real need? Collect 10–20 examples from stakeholders.
- Where will users talk to the bot: Snowflake Intelligence, Teams, or a custom app?

**Step 3: Size measurement**
- Draft the unified view (A) and estimate its token count with the agent's tokenizer, or approximate it from the YAML.
  Compare against the 100k-token guideline. Under about 50k leaves room for agent instructions and conversation history.

**Step 4: Evaluation set**
- About 30–50 questions per project, plus about 15 cross-project questions and about 15 deliberately ambiguous ones
  (terms from the conflict register). Each needs expected SQL or an expected result.
- Use Cortex Agent evaluations (`user-guide/en-user-guide-snowflake-cortex-cortex-agents-evaluations.md`). Evaluations
  can target specific agent versions (GA 2026-08-21), so candidates can be compared side by side.

**Step 5: Prototype the 2–3 surviving candidates and measure**
- Measure answer accuracy per project, routing accuracy (for B and C), cross-project coverage, p50/p95 latency, and
  credits. Get latency and credits from `CORTEX_AGENT_USAGE_HISTORY` and agent monitoring traces.
- Run a negative test for access: a role with one project's access must not see another project's rows or tools. This
  must include the silent-skip behavior of toolsets.

**Step 6: Decide with this rule of thumb, then confirm against the measurements**

| Finding | Leaning |
|---|---|
| Empty conflict register (or only type-a), view under ~100k tokens, cross-project questions matter | **A / A′** |
| A few type-b conflicts, the same users across projects | Rename and use A. If renaming is refused, use **E** |
| Hard access separation between project audiences | **D or E** (or A′ with row access policies, if the definitions agree) |
| Large shared core, small distinct deltas, `IMPORTS` reaches GA | **C** |
| Project known from the app context, plus cross-project reporting needed | **F** on top of D/E |
| Projects are near-identical and differ only by subtle definitions | **Avoid B.** Routing between similar views is the documented weak spot |

**My prior, before any measurement:** with heavy overlap, one department, and "no contradictions" as a working
assumption, **A′** (one agent, one view, project context passed through session attributes or variables) is the best
starting point. **E** is the escape hatch if the conflict register shows real semantic clashes or if access must be
hard-separated. Step 1 is the cheapest step and decides most of this, so do it first.

## Verification (how we'll know the choice was right)
- On the Step 4 evaluation set, the chosen option is at least as accurate per project as the per-project baseline (D),
  so unifying has no hidden accuracy cost.
- Ambiguous and conflict-register questions resolve to the correct project's definition, or ask for clarification
  through `AI_QUESTION_CATEGORIZATION`.
- Access negative tests pass.
- p95 latency and cost per question are within the budget agreed with stakeholders.
- Before committing, re-check the Preview items (`IMPORTS`, toolsets GA status, relationship paths) against live docs.
  The corpus snapshot is from 2026-09-23.
