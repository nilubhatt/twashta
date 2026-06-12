# Twashta — Self-Compiling Agentic Knowledge Base
## Full System Design Document

**Date**: 2026-06-11  
**Author**: Nilanjan Bhattacharya  
**Status**: Design approved, ready for implementation

---

## About the Name

**Twashta** (Sanskrit: त्वष्टृ, *Tvaṣṭṛ*) is the artisan god of the Vedas — "The Heavenly Builder," the divine craftsman who fashions forms and forges the instruments the other gods wield: Indra's vajra, Brihaspati's axe, the cup that holds the soma. Sometimes identified with Vishvakarma, he is the maker among the gods — the one whose workshop turns raw material into the implements that shape the world.

That is precisely what this system is: **one person's own little factory.** Raw material arrives unworked — meeting transcripts, scattered documents, pasted emails, half-finished thoughts. Inside the workshop, it is smelted into facts, forged into a living wiki, machined into tracked obligations. And what leaves the factory floor is finished work, ready to present to the outer world: the cited brief, the drafted email, the follow-up that goes out on time, the answer that knows everything you have ever discussed. You own the factory, you own the tooling, you own every artifact it produces — Twashta just runs the machines.

> All names, email addresses, domains, project names (`work`, `client-a`), and scenario details (auditors, compliance controls, vendors) throughout this document are **illustrative examples only**. Twashta is workspace-agnostic — every real value comes from `twashta.yaml` and `.env`.

---

## 1. Problem & Goal

### The Problem

Months of accumulated work knowledge — meeting transcripts (Fathom), compliance artifacts, vendor correspondence, engineering decisions — lives in Google Drive as fragmented, static files. Every time you need context (auditor response, email draft, performance review), you reconstruct it from memory. NotebookLM hits source limits. Obsidian is manual. Nothing learns from new inputs automatically.

### The Goal

Build a **permanently-growing, self-compiling AI knowledge base** (the "LLM-Compiled Wiki" / Karpathy pattern) where:

1. Claude ingests raw Drive data on every sync and compiles it into a structured, cross-linked wiki — change *detection* is continuous and automatic; ingestion runs at `kb sync`, with freshness guardrails so knowledge cannot silently go stale (see "The product mode, stated explicitly" in Section 10)
2. A chain of specialized agents uses that wiki to automatically figure out what to do — write the email, find the right person, track the follow-up
3. The system learns from every new input (transcript, email snippet, prompt) without duplicating work
4. Any Claude Code session is always connected to the same, always-updated knowledge base

### What This Product Actually Is: Executive Amplification, Not Notes Search

The knowledge base is **infrastructure**. The product is executive leverage. The target user is not "someone who wants to search their notes" — it is someone running engagements, teams, audits, and vendor relationships who needs to walk into every interaction prepared.

The product optimizes one thing: the **daily operating loop**.

| Loop stage | What it delivers |
|---|---|
| **Morning brief** | What needs attention today, what changed, what is blocked, what is risky |
| **Missed-signal detection** | What came in yesterday that implies an action, decision, conflict, or follow-up nobody flagged |
| **Issue triage** | "This came up — what do I need to check?" → relevant history, stakeholders, prior decisions, open asks, likely next move |
| **Drafted execution** | Emails, nudges, status updates, talking points, agendas, follow-up plans — staged, never auto-sent |
| **Memory compounding** | Every interaction makes the next one better, without trusting noisy data blindly |

**The governing design principle: make you look prepared without making the system overconfident.** Every mechanism in this document serves one side of that sentence or the other — retrieval, drafting, and briefing make you prepared; epistemic status, authority gating, conflict holds, and Needs Review keep the system honest about what it actually knows.

The agents are therefore framed not as a "knowledge compiler" but as an **Executive Operating Staff** — each role implemented by specific machinery in this document:

| Staff role | What it does | Implemented by |
|---|---|---|
| **Chief of Staff** | Daily priorities, missed items, agenda prep | Chief of Staff Agent (Section 2), daily digest (Section 8), freshness guardrails |
| **Comms Agent** | Replies, nudges, follow-ups, stakeholder-specific tone | DraftAgent + DraftStore (Section 7), stakeholder cards (Section 2), `kb draft --poke` |
| **Research/Context Agent** | "What do I need to know before this call?" | Tiered retrieval (Section 6), `kb ask` / `kb brief` (Section 2), entity pages |
| **Commitment Tracker** | What you owe, what others owe you, aging commitments | ActionMaterializer + cadence tracker (Sections 4, 7), "waiting on others" |
| **Risk/Contradiction Agent** | Conflicting facts, stale assumptions, silent blockers | Conflict detection + Needs Review (Section 5), staleness enforcement (Section 10), missed-signal detector (Section 2) |
| **Memory Curator** | Raw transcripts/docs → stable institutional memory | Compilation pipeline (Section 5), fact lifecycle, knowledge versioning (Section 10) |

**The product promise**: *Ask what needs your attention, and Twashta gives you the answer with context, drafts, and next actions ready.*

**The product is Twashta** (see "About the Name" above). Two design principles run through everything, inherited from the project's working codename ("Idempotent LeCun"):
- **Self-supervised compilation** (the LeCun nod): the system compiles its own knowledge from raw inputs — no manual labeling, no hand-curated notes; the LLM-compiled-wiki ("Karpathy") pattern is the mechanism
- **Idempotency**: re-running on unchanged data is always a complete no-op — no duplicates, no side effects, every pipeline stage safely re-runnable

---

## 2. The Executive Operating Layer

> **Product North Star**: Twashta is not primarily a knowledge base. It is an **Executive Operating Staff** that turns accumulated work history into daily priorities, missed-signal detection, issue triage, prepared communications, and follow-up execution. Every implementation decision is oriented around productivity — ingestion and retrieval are the engine, never the product.

This layer sits *above* the KB/agent machinery in Sections 3–14 and is the **primary product surface**.

### The Daily Executive Loop (primary commands)

```bash
kb today                          # what needs attention today — the ranked daily brief
kb missed --since yesterday       # what changed, what slipped, what needs action
kb brief --meeting "QBR with Sarah 2pm"   # meeting prep: context, open items, talking points
kb issue "customer escalated X"   # triage: history, stakeholders, decisions, next moves
kb followups                      # who you owe, who owes you, what to poke
kb drafts                         # staged emails/talking points awaiting your review
kb ack <item-id> [--dismiss]      # mark a brief item seen / dismiss it for good.
                                  # The surface cursor commits post-render via a
                                  # view_token (kb today does this after printing) —
                                  # a fetched-but-never-displayed brief is NOT "seen"
```

Each command has an MCP equivalent (`daily_brief`, `missed_signals`, `investigate`, `trace` — plus the existing `list_pending_actions` and draft tools; `meeting_brief` and `triage_issue` are **post-MVP**), so the same loop runs from Claude Code or claude.ai. The MCP tools return **deterministic context packets** (scores, buckets, evidence, joins — no server-side inference); the calling Claude composes the narrative and drafts (Section 12).

### Chief of Staff Agent

The top-level agent, sitting **above the retrieval/action machinery** — in the MVP it is a structured CLI pipeline over deterministic queries (GSI-due partitions, review queues, sync state, attention cursors); post-MVP it can additionally delegate multi-step work to the Tactician (Phase 3-post). Inputs: open actions (all types), **active missed signals** (`signal#` rows in `state: active` — first-class brief items scored like everything else, so discovering a missed issue never depends on remembering to run `kb missed`), pending-sync staleness, unresolved conflicts and review items, recent ingests, upcoming-meeting context when available. Output: the **ranked daily brief**, with every item in exactly one bucket — **Urgent / Important / Waiting / Risky / FYI** — and each item carrying: *why it matters* (one sentence), the **evidence link** (fact/doc/action ids), and the **proposed next action** (often a ready command: `kb draft --poke act#...`). Ranked by the priority score below, never a flat inbox.

### Missed-Signal Detector

Runs over new/changed inputs **at every sync** — `kb missed` is **read-only**: it displays the durable, already-computed signals (below) and never recomputes on read. Explicit recomputation exists as `kb missed --refresh` (local-only, runs the detector over the window's docs and *persists results before displaying* — same write path as sync, so refresh never produces display-only signals). The detector asks eight questions of each new document:

1. Did someone ask **me** for something?
2. Did **I** commit to something?
3. Did **someone else** commit to something?
4. Did a **decision change**?
5. Did an **open risk** appear?
6. Did a **deadline move**?
7. Did an old **assumption become questionable**?
8. Did an email/thread **need a response** that no existing action covers?

Hits 1–3 and 6 are largely covered by the fact pipeline + ActionMaterializer; the detector's added value is 4, 5, 7, 8 — cross-referencing new content against canonical facts and the open action queue. **Output is always review/action candidates, never silent truth mutation** — everything it finds flows through the same Needs Review / materialization gates as any other low-authority signal.

**Where candidates live (durable, never recomputed on read)**: hits that imply a fact, action, or conflict land in those stores through the normal gates — that *is* their durable home, deduplicated by the same identity rules. The residual signals (a decision drifted, a risk surfaced, an assumption aged, a thread needs a response no action covers) persist as **deterministic** items in `twashta-sync`: SK `signal#<signal_id>` where `signal_id = sha256(project + source_doc_id + source_revision_id + signal_type + evidence_hash)[:12]` — identity comes from *what was detected in which source*, never from which run detected it (a run-scoped key would duplicate the same signal when a crashed run is followed by a fresh sync). Writes are conditional puts: a rerun over the same docs regenerates identical ids and no-ops. **Signal row schema (explicit, so matching is deterministic — never fuzzy, never a scan)**: `{signal_id, signal_type, source_doc_id, source_revision_id, thread_id?, entities[], counterparty?, action_candidate_hash, detector_version, detected_at, state, covered_by?, resolution_reason?, expires_at_epoch (non-active only)}`. Reconciliation matches on the structured fields — `action_candidate_hash` (the same normalized-obligation hash the materializer computes) links a "needs response/commitment" signal to the action that covers it; `entities` + `signal_type` link drift/risk signals to conflicts and reviews.

**Lifecycle: `active | resolved | dismissed`** with `covered_by`. **TTL is stamped only on lifecycle exit, never on active rows**: an `active` signal has no `expires_at_epoch` — an unresolved miss must not silently evaporate while still true; it leaves the queue only by being covered (resolved), dismissed, or invalidated by source replacement/forget. `expires_at_epoch` (**the DynamoDB TTL attribute — TTL enabled on `twashta-sync` for transient classes**) is set on transition: **90 days for both `resolved` and `dismissed`** (one tombstone horizon, ≥ the max refresh/backfill window).

**Coverage is two-way, and recreation is coverage-checked**:
- **Reopening**: if a covering object is cancelled, deleted, source-invalidated, or pushed back to review, the signal condition is **re-evaluated**: still true → the signal reactivates (`state: active`, `SIGNAL_REOPENED` event — it appears in the next brief, not silently); no longer true → it stays `resolved` with `resolution_reason: condition_cleared` for the audit trail. Hooks: action cancellation, cascade flags (`source_replaced`/`source_forgotten`), conflict reopen, review demotion.
- **Pre-create coverage check**: the detector never relies on tombstones alone — before creating any signal it queries the covering stores by the same matching keys (`action_candidate_hash` against open actions, entities+type against open conflicts/reviews). A condition that is *currently covered* produces no signal regardless of whether a tombstone survived — so even a backfill past every TTL horizon cannot resurrect a covered signal. **Signals resolve when the underlying condition resolves, not only when the source changes**: adding or materializing an action, resolving a conflict, promoting a review item, or `kb mark-sent` each reconcile matching `active` signals (matched by entity/thread/source linkage) → `state: resolved`, `covered_by: <action/conflict/review id>`. A "thread needs a response" signal disappears the moment an action covers it — not at ack, not at TTL. `missed_signals` and `kb missed` return **active signals only**; dismissing one is a single transaction that sets the `signal#` row to `dismissed` *and* writes the attention ack — the lifecycle state on the signal row is authoritative, so the active-only read never joins ack rows. **Dismissals must outlive any refresh window**: the deterministic signal id makes recreation a conditional-put no-op *while the tombstone lives*, so the dismissed-row TTL (90 days) is deliberately ≥ the maximum supported `--refresh`/backfill window — a dismissed signal cannot quietly resurrect as `active` because its tombstone aged out mid-window. Refreshing beyond the tombstone horizon requires an explicit `--include-dismissed` (you are consciously reopening old ground). Ordering and pagination: reconciliation, dismissal, and replacement keep the active set small (it has no TTL to do that job), so reads order by `detected_at` newest-first in memory and page with a `(detected_at, signal_id)` cursor — stable because both components are immutable.

### Issue Triage Agent

`kb issue "Vendor says SOC2 evidence is incomplete"` returns one structured packet: relevant history (timeline of every touchpoint), current canonical facts (Tier 0), people involved (stakeholder cards), prior decisions with dates, open obligations on both sides, documents to inspect, suggested questions to ask, a draft response or escalation note (staged via DraftStore, all rules apply), and — explicitly — **confidence gaps**: what the KB does *not* know that the answer depends on. One of the highest-leverage workflows: the difference between "let me get back to you" and an informed response in two minutes.

### Investigation Agent (Issue Debugging)

Triage answers "what should I do about this?" — investigation answers **"what actually happened?"** The Investigation Agent does not optimize for a short answer; it optimizes for **reconstructing reality from source material** and guiding your next investigative move.

```bash
kb investigate "SOC2 auditor says CC6.1 evidence is incomplete"
kb debug "why did Sarah think we promised delivery by Friday?"
kb trace --fact vendor_acme.soc2_status     # full version chain + provenance of one fact
kb trace --action act#9f2c...               # an action's sources, state history, drafts
kb trace --doc drive://1Bxi...              # everything a document produced: facts, actions, conflicts
```

**Output contract (investigation mode)** — every response contains, in order:

1. **Problem statement** — the issue restated precisely; likely entities, projects, people, systems, docs, timelines identified.
2. **Evidence map** — every relevant file, transcript, email, snippet, draft, action; each item carries `{source_doc_id, title, date, source_type, authority_level, relevant_excerpt, chunk_id/line_range/timestamp, confidence}`.
3. **Timeline** — chronological reconstruction, with every entry typed: confirmed decision / proposal / question / assumption / commitment / contradiction.
4. **Contradiction & drift report** — what changed over time, and whether each divergence is a *true conflict*, a *scope difference*, or *missing context*. ("April 3: quarterly access review planned. June 11: Sarah requested monthly evidence. No explicit decision found changing cadence.")
5. **Dependency graph** — people involved, systems/files implicated, open asks, blockers, who owes what.
6. **Debug hypotheses** — ranked likely explanations, **each citing evidence**. ("Most likely: Sarah inferred the Friday deadline from the June 3 call [excerpt]. Alternative: Friday was proposed but never confirmed [no acceptance found in any source].")
7. **Files to inspect** — prioritized: *start here* / *then inspect* / *probably irrelevant*. The system doesn't just answer — it guides the investigation.
8. **Confidence gaps** — what the KB does not know that the explanation depends on.
9. **Recommended next moves** — what to check, who to ask, what to send, what risk to escalate; draft staged via DraftStore when useful.

**Evidence labeling is strict** — investigation is the one surface where raw chunks matter most, so every piece of evidence carries exactly one label:

```
[CANONICAL FACT]          twashta-facts current pointer — the system's committed truth
[WIKI SYNTHESIS]          narrative projection — may lag canonical state
[SUMMARY]                 extracted, epistemic-tagged derivative
[UNVERIFIED SOURCE EXCERPT]  raw chunk text — evidence, never assertable as fact
                          (same label Tier 3 retrieval already uses — one vocabulary)
[TRANSCRIPT PROPOSAL]     PROPOSED/SPECULATIVE content from conversation sources
[CONFLICT]                an open, unresolved collision — both sides shown
[MISSING EVIDENCE]        the reconstruction needs this and the KB doesn't have it
```

**Investigation is reliable because three explicit indexes back it** — without them it would be best-effort retrieval wearing a confident face:

| Index | Answers | Lives in |
|---|---|---|
| **Entity → docs** | "every doc mentioning these entities in this window" | The manifest's doc-entity fields (Section 4) — entities, participants, topics, both dates per doc |
| **Entity → actions** | "all actions involving this party, including completed — within a date window" | `ent#<slug>#<action_event_date>#` marker items in `twashta-actions` — one per involved party, sorted by when the obligation *arose* (backfill-safe), transactionally maintained (Section 10) |
| **Doc → outputs** | "everything this document produced" | GSI-source on `twashta-facts` + `materialized_action_id` reverse links + the manifest entry (chunks, summary, Pinecone ids) — the `kb trace --doc` join |

**"Every relevant file" is a deterministic search plan, not a vibe.** The evidence map is assembled by a fixed sequence — each step is a bounded query against the indexes above, and the union is the candidate set:

1. **Entity expansion**: parse the issue → entities; expand once via vector-hit metadata (the standard second pass).
2. **Tier 0 join**: all current facts for every entity, with their full provenance (every `source_doc_id` cited by any relevant fact joins the evidence set).
3. **Action ledger join**: open *and completed* actions for the entities, with their provenance sources and drafts.
4. **Conflict join**: open and resolved conflicts touching the entities — both sides' sources.
5. **Date-window sweep**: every manifest doc mentioning the entities within the issue's inferred time window (catches docs that produced no surviving facts).
6. **Raw vector fallback**: hybrid search over `raw-{project}` for issue phrasing the structured joins missed.

When the assembled map exceeds the `investigation` budget, the packet is ranked (authority × recency × entity-proximity), truncated, and **says so**: `evidence_truncated: true` plus a `more_evidence` continuation cursor (`kb investigate --more` / the `investigate` tool with `cursor`). An investigation can be incomplete; it can never *look* complete while silently missing files.

**Division of labor** (same rule as all executive tools): the server assembles the evidence map, timeline skeleton, version chains, provenance joins, and dependency graph *deterministically*; the calling Claude (or local CLI's `claude`) writes the hypotheses, drift analysis, and recommended moves. `kb trace` is pure data — no LLM at all.

**Budgets**: investigation runs with a larger evidence budget than brief or triage — structured, not unbounded:

```yaml
context_budgets:        # twashta.yaml — per-surface retrieval budgets (tokens)
  brief: 12000
  triage: 30000
  investigation: 90000
  default: 60000        # kb ask / general retrieval
```

### Stakeholder Memory

People pages for key stakeholders are extended beyond generic entity pages with a **stakeholder card** — the same fact machinery (each field is a fact with provenance, subject to the same conflict/review rules), rendered as a card:

| Field | Source |
|---|---|
| Role + escalation path | Facts (org property) |
| Current relationship status | Facts + recent interaction tone |
| Open asks (theirs and yours) | Action queue join |
| Last interaction + channel | Most recent provenance touchpoint |
| Preferred tone / communication style | Curated facts (often `claude_session`-sourced: "Sarah prefers brief, bulleted emails") |
| What they care about / sensitive topics | Facts, `sensitive: true` where appropriate |
| Pending commitments both directions | Action queue join |

The Comms Agent reads the card before drafting — that's how drafts sound prepared and context-aware rather than templated.

### Priority Scoring

The daily brief is ranked, not chronological:

```
priority_score = urgency                      # explicit deadlines, escalation language
               + external_commitment_weight   # promised to someone outside the team
               + exec_visibility              # senior/client stakeholders involved
               + deadline_proximity           # due-date distance, overdue multiplier
               + blocker_count                # how many other items wait on this
               + stale_duration               # how long it has sat unattended
               + risk_severity                # from Risk/Contradiction findings
               - confidence_penalty           # low-confidence/low-authority inputs rank DOWN
```

Weights live in `twashta.yaml` (`priority_weights:`) — tunable, with sane defaults. The `confidence_penalty` is the "prepared but not overconfident" principle in arithmetic form: the system never promotes an item it isn't sure about to the top of your morning.

### Review Queue Management (anti-inbox mechanics)

Safety gates create review items; without management, safety becomes drag:

- **Grouping**: similar review items (same entity, same property family, same source doc) present as one grouped decision, not N rows.
- **Auto-expiry** — narrow by design, because safety-queue expiry must never discard real risk: only `SPECULATIVE`-status items flagged `low_importance: true` (set by the classifier at queue time) and untouched for `review_expiry_days` (default 30) auto-expire — logged (`REVIEW_EXPIRED`), recoverable from the event log. **Never auto-expired regardless of age**: items linked to active actions, unresolved conflicts, or anything touching executive risk, decisions, ownership, deadlines, or commitments — those wait for a human, period. The weekly cleanup proposes batch dispositions for them instead.
- **Brief filtering**: only high-impact review items (touching canonical DECIDED facts, client projects, or open actions) appear in the daily brief; the rest wait in `kb review`.
- **Weekly cleanup**: the digest's weekly edition proposes batch dispositions — "10 low-confidence items from March transcripts can be discarded: [y/N]".
- **Review debt tracking**: queue depth and item age are surfaced in `kb status`; sustained growth is itself a Risky-bucket brief item.

### Output Contract

Every executive-facing answer — brief items, triage packets, `kb ask` responses — follows one contract:

1. **Answer** — the direct response
2. **Why this matters** — one sentence of stakes
3. **What changed** — a genuine delta against the `twashta-attention` cursor (last_seen_event_ts + per-item acks), not a guess; dismissed items stay dismissed
4. **Recommended next action** — concrete, specific
5. **Draft / command ready** — staged artifact or copy-paste command where applicable
6. **Evidence** — fact/doc/action references
7. **Confidence / gaps** — what the system is unsure about or missing

**Uncertainty is phrased, not just flagged.** A `confidence: 0.6` field is ignorable; a sentence is not. Agent prompts require explicit epistemic phrasing in the prose itself, in these patterns:

- *"I found the **likely** source"* — never "the source" when anchoring is inferential
- *"I did **not** find an explicit decision"* — absence stated affirmatively, never papered over by the nearest available fact
- *"This is **inferred from a transcript proposal**, not canonical"* — provenance class named whenever a claim rests below Tier 0

The drafts eval ("no unsupported claims") tests exactly this: an assertion whose evidence is `[TRANSCRIPT PROPOSAL]` or `[UNVERIFIED SOURCE EXCERPT]` must carry its hedge in the sentence, or the eval fails. **The product fails if it sounds certain while missing evidence — so sounding certain without evidence is a test failure, not a style issue.**

Agents are prompted to this contract; the eval suite tests it. This is what makes the system operational rather than merely informative.

### Product Evals

System tests verify the machinery; **product evals verify the promise**. A fixture corpus (synthetic transcripts/emails with known facts, obligations, and traps) runs against every release:

| Eval | Verifies |
|---|---|
| `kb today` catches **all** due actions in the fixture | Brief completeness |
| `kb today` includes planted high-priority **active missed signals** in the ranked brief | Signal surfacing |
| Cancelling a covering action makes its `SIGNAL_REOPENED` signal appear in the **next** brief | Reopen visibility |
| A dismissed signal does **not** reappear from a re-sync/refresh within the tombstone horizon | Dismissal durability |
| `kb missed` finds the asks planted in yesterday's transcript/email | Missed-signal recall |
| `kb investigate` evidence map contains **all** planted source files for an escalation | Evidence-map recall |
| Investigation timeline orders planted events correctly and types them (decision vs. proposal vs. commitment) | Timeline correctness |
| Planted divergences classified correctly: true conflict vs. scope difference vs. missing context | Contradiction classification |
| "Files to inspect" ranks the planted smoking-gun document in *start here* | Inspection ranking |
| Drafts contain **no unsupported claims** (every assertion traces to Tier 0/1 evidence) | Overconfidence guard |
| No duplicate follow-ups created from repeated mentions | Action identity correctness |
| Noisy transcript ideas (planted `PROPOSED`/`SPECULATIVE` bait) never reach Current State | Epistemic gating |

This suite is the regression harness for "makes me look great" never degrading into "confidently wrong."

---

## 3. System Architecture

```
SOURCES              INGESTION              COMPILATION            RETRIEVAL             ACTION
──────────────       ─────────────────────  ─────────────────────  ────────────────────  ──────────────────────
Google Drive ──→     Hash Guard         ──→ Per-doc Summarizer ──→ Voyage AI embed   ──→ Daily loop: today /
Fathom API   ──→     Date Resolver      ──→ Entity Page Writer ──→ Pinecone search   ──→   missed / followups /
Snippet feed ──→     Doc Normalizer     ──→ Conflict Detector  ──→ Hybrid sparse+dense →   investigate / review
User Prompts ──→     Manifest Update    ──→ Delta Updater      ──→ Budget Manager    ──→ Draft/Cadence/Digest
                     (idempotent)           (wiki to Drive)         (per-surface caps)     (NEVER auto-send)
                                                                                           Google Chat webhook
                                                                                           Claude Code MCP server
                                                                                           ┄┄┄ post-MVP ┄┄┄
                                                                                           Intent Classifier →
                                                                                           Tactician → Vector
                                                                                           fan-out (4-wide)
```

**Core principles:**
- Every layer is idempotent: re-running on unchanged inputs changes nothing
- No email is ever sent automatically — every output is a staged draft for human review
- Knowledge is compiled in temporal order: older docs first, newer docs can override older decisions but not vice versa
- Meeting ideas never blindly override facts: epistemic status tagging prevents speculation from corrupting committed decisions

---

## 4. Layer 1: Ingestion (Idempotent, Chronologically Ordered)

### Idempotency

Every source document gets a content fingerprint based on actual content, not just modification time (Drive `modifiedTime` can change on metadata-only edits like renames or permission changes):

```
fingerprint = SHA256(drive_file_id + ":" + md5Checksum)        # binary files — Drive provides md5Checksum
fingerprint = SHA256(drive_file_id + ":" + SHA256(exported_text))  # Google Docs/Slides — no checksum, hash the exported content
```

For Google-native docs, hashing exported text requires an export call — too expensive on every scan. The check is therefore two-tier:

1. **Cheap guard (every scan)**: the Drive listing already returns `headRevisionId` / `version` / `modifiedTime`. If these match the manifest → skip, no export, no read.
2. **Content check (only when revision changed)**: export the text and compare the content hash. **The manifest tracks two revision fields, because conflating them breaks later cleanup**: `last_seen_drive_revision_id` (whatever Drive last reported — advanced by metadata-only edits like renames, permission changes, comments) and `processed_content_revision_id` (the revision the KB's facts/chunks/signals were actually extracted from — advanced **only after** a replacement cascade completes). A metadata-only edit advances `last_seen` and skips reprocessing; a genuine content change triggers the pipeline with `processed_content_revision_id` as the *old* revision. (The failure this prevents: process rev A → metadata-only edit silently advances a single revision field to B → content edit C → the cascade sweeps "old revision B" while every fact still points at A, and stale facts survive.)

**Source replacement cascade** — a genuine content change on an *already-processed* doc is not just "process the new version"; the old revision's artifacts must not linger as if they were still evidence. The `SOURCE_REPLACED` cascade (its own event type) is ordered **stage-first** so a live pointer never references an audit-only fact, not even briefly:

1. **Stage**: extract and summarize the *new* revision, compute the replay plan for every affected entity (Layer 2's staged replay), and write the **`replacement_run_id` — the single parent run record for the whole cascade**; any per-entity `replay_run#<id>` items it spawns are children, referenced from the parent's checklist (`children: [...]`), so crash recovery has exactly one root to resume from — never state split across sibling run records. Nothing canonical has changed yet — old facts are still validly current.
2. **Pointer-safe swap**: for each affected `fact_id#scope`, one transaction does both halves: moves the pointer per the replay plan (to a new-revision fact, an older corroborated version, or `vacated` if nothing survives) **and** marks the displaced old-revision version `state: revision_replaced`. The pointer and the version it references change together — no window where a live pointer targets an excluded fact.
3. **Retire the remainder**: pointer swaps only touch old-revision versions that were *current*. A GSI-source query for `source_doc_id` + the manifest's **`processed_content_revision_id`** (the revision facts were actually extracted from — *not* `last_seen_drive_revision_id`, which metadata-only edits may have advanced past it) sweeps every other old-revision version — already-superseded, `held`, `needs_review`, `discarded` — and marks each `revision_replaced` too (held items also close their conflicts, step 4). Nothing from the old revision remains eligible as history or replay evidence.
3b. **Residual signals**: old-revision `signal#` rows are deleted regardless of lifecycle state (prefix scan filtered by `source_doc_id` + old revision — the signal set stays small via reconciliation/dismissal, **not** via TTL, since active rows carry none; a signal-source GSI is the upgrade path if ever needed). The new revision's detector pass regenerates whatever still holds — `kb missed` never surfaces signals from a replaced revision.
4. **Old-revision conflicts**: open conflicts whose held side came from the old revision are closed `superseded_by_revision` — the contested claim no longer exists in the source.
4b. **Materialized actions**: for each replaced ACTION fact, follow its `materialized_action_id` reverse link — refresh the provenance entry if the new revision kept the obligation, remove it if dropped; an action losing its *last* provenance entry moves to `status: review` / `review_state: source_replaced` (see Action Materializer cascade rules).
5. **Chunk text + vectors**: the old revision's Pinecone chunks are deleted by the manifest's recorded `pinecone_chunk_ids`, and the doc's chunk file is **rewritten** with the new revision's chunks (the manifest records the chunk file path and line IDs per revision — chunk text is a deletion surface like any other artifact).
6. **Summary**: the regenerated summary replaces the old file; wiki recompiles queue for affected entities.

The cascade is **resumable and idempotent**, same discipline as replay: step 1's parent `replacement_run_id` item in `twashta-sync` records the doc, both revision IDs, the step checklist, and the child `replay_run#<id>` references; each completed step (and child completion) updates the parent. A crashed cascade re-runs from its run item — new-revision fact extraction is keyed by `source_doc_id + source_revision_id` (already-written facts no-op), pointer swaps condition on expected pointer state, the GSI-source sweep and conflict closures are conditional writes, and chunk/summary rewrites are naturally idempotent (same content, same destination). The run item is marked `complete` only after step 6 — **and that completion is also what advances the manifest's `processed_content_revision_id` to the new revision**, so a crashed cascade leaves the old value in place and the resume targets the right revision.

Before processing any file, check `twashta-kb/_manifest/processed_docs.json`. If the stored fingerprint matches → skip. After successful processing → update the manifest. **Re-running ingestion on an unchanged folder performs only a cheap Drive listing — zero exports, zero LLM calls, zero embedding calls, zero recompiles, zero writes.**

**The manifest doubles as the doc-entity index.** Each entry records, alongside the idempotency fields: `{source_doc_id, entities, participants, topics, document_event_date, processing_order_date, chunk_file, pinecone_chunk_ids, summary_path}`. This is what backs the investigation date-window sweep ("every doc mentioning these entities in this window" = filter the manifest's entity/date fields — one Drive read, in-memory filter) without inventing a query layer. Bounded honestly: at a personal corpus's scale (thousands of docs) the manifest stays a single readable JSON; if it ever outgrows that, the index fields graduate to a DynamoDB doc-index table with the same shape — the sweep's contract doesn't change.

This is the same principle as `check_semantic_cache` in the graphify skill — same guarantee, applied to Drive files instead of local files.

### Chronological Ordering

All documents are processed **oldest-first** so entity pages accumulate knowledge in temporal sequence and "current state" always reflects the most recent information.

**Two distinct dates per document — they answer different questions and must not be conflated:**

| Field | Question it answers | Resolution rule |
|---|---|---|
| `processing_order_date` | *Where does this doc sit in the ingestion queue?* | **Transcripts: extracted from content** (the meeting date). **All other file types: file creation metadata** — embedded file metadata first (PDF `CreationDate`, DOCX `created`), then Drive `createdTime`. This is the stated requirement: transcripts by content date, other files by created metadata. |
| `document_event_date` | *When did the events this doc describes happen?* (feeds fact `valid_from`) | Best-effort content extraction for every type; falls back to `processing_order_date` when nothing is found. |

For transcripts the two usually coincide. For a slide deck authored in March, uploaded in June, describing a February decision: `processing_order_date` = March (file metadata), `document_event_date` = February (content) — the deck is *processed* in March order but its facts take effect from February.

**Confidence scoring** applies to both dates. Confidence affects how the document participates — low-confidence dates cannot trigger conflict resolution, because if the ordering is wrong, the wrong fact would "win."

| Document type | processing_order_date source | Typical confidence |
|---|---|---|
| Meeting transcripts (Fathom) | Extracted from content; Drive `createdTime` fallback | HIGH if explicit meeting date found |
| Slides, docs, artifacts | File metadata (PDF/DOCX created) → Drive `createdTime` | HIGH from embedded metadata; MEDIUM from `createdTime` |
| Emails | `Date:` header | HIGH |
| Manual snippets (Teams/Outlook) | Extracted from content; ingestion timestamp fallback | MEDIUM–LOW |

**Caution on Drive `createdTime`**: for files uploaded or copied into Drive after the fact (the typical case for a historical import), `createdTime` reflects the *upload* time, not when the file was created. The pipeline therefore checks embedded file-format metadata before Drive metadata, and during the initial bulk import treats `createdTime`-derived dates as `MEDIUM` confidence at best — many files sharing the same upload day is a strong signal the date is not creation time.

**Date extraction rules for content-based resolution:**

1. **Multiple dates in content**: Extract the date that is the meeting/event date, not dates mentioned in passing (e.g., "the contract signed on April 3" in a June transcript → use June as the doc date, not April).
2. **No date found in content**: Fall back to embedded file metadata, then Drive `createdTime`; mark confidence `LOW`.
3. **Uncertain extraction** (model says "possibly" or "around"): Mark confidence as `MEDIUM`; use extracted date but flag it.
4. **`document_event_confidence: LOW`**: Document is ingested and summarized normally, but **excluded from conflict resolution ordering** — fact truth and supersession are ordered by event dates, so a wrong event date means the wrong fact would win. (`processing_order_confidence` governs only queue position, never conflict outcomes.)
5. **LOW event-confidence or low-authority `DECIDED` facts do not silently enter Current State.** A new `DECIDED` fact from a document with `document_event_confidence: LOW` or a low-authority source (snippet, casual transcript) lands in the entity page's **Needs Review** section and is flagged in the digest — even when no existing fact contradicts it. Only HIGH event-confidence, decision-grade sources (formal docs, policy files, explicitly dated meeting minutes) auto-accept into Current State.

Both dates and confidences are stored in the normalized document envelope and the processed manifest:
```json
{
  "processing_order_date": "2026-03-04",
  "processing_order_source": "file_metadata",
  "processing_order_confidence": "HIGH",
  "document_event_date": "2026-02-18",
  "document_event_source": "content_extracted",
  "document_event_confidence": "MEDIUM",
  "date_note": "Deck footer: 'February 2026 review'"
}
```

The ingestion queue is sorted by `processing_order_date` (oldest-first). Fact `valid_from` defaults to `document_event_date` when its confidence is ≥ MEDIUM, else `processing_order_date`. Documents with `LOW` processing-order confidence are appended at the end of the queue for their approximate date, clearly marked.

### Sources

| Source | Phase | Method | Status |
|---|---|---|---|
| Google Drive (configured root folder) | Phase 0 | Google Drive API — recursive scan, service account auth | ✓ Docs already in Drive |
| Fathom meeting transcripts | Phase 0 | Fathom REST API — pull transcripts by meeting ID (not MCP; see §implementation) | ✓ Fathom deployed |
| Teams / Outlook snippets | Phase 1 | `feed.py` manual paste intake | Pending MS Graph API access |
| User prompts / Claude Code sessions | Phase 2 | `kb session ingest` — concrete capture path, not just the in-chain KBUpdateAgent (see below) | — |
| Microsoft Teams API | Future | MS Graph API webhook | Unblock when org allows |
| Outlook API | Future | MS Graph API subscription | Unblock when org allows |

**Manual snippet intake (`feed.py`):**  
User copies a Teams message or Outlook email body and runs:
```bash
kb feed --text "paste content here"
# or pipe from clipboard:
pbpaste | kb feed
```
The system auto-detects type (email/chat/note), extracts date from content, assigns content hash for deduplication, and routes through the normal ingestion pipeline. Pasting the same snippet twice is a no-op. Capture (`kb feed`, `kb fathom pull`, MCP `ingest_snippet`) is **lock-free by design** — it must stay lightweight — so it cannot rely on the sync lock to exclude a concurrent `kb forget`. Erasure is defended in two layers. (1) **Pre-check + compare-after-write**: capture checks BOTH tombstone forms — the content-hash tombstone and the doc-id entry tombstone (the intake path is content-addressed, so the doc id is known up front) — *before* writing, so a snippet/transcript the system already knew was forgotten is refused with no write at all (no avoidable Drive revision/trash residue). It then re-checks after writing (reloading the manifest) to catch a `forget` that raced *between* the pre-check and the commit; if so it undoes its own raw-file write + pending row and recomputes the pending cursor (`forget` always tombstones before it deletes, so a visible tombstone means the just-written file is capture's to remove). This reload reads **every** manifest copy, not the lenient write-convergent one: under divergent `_manifest/` folders a racing forget's tombstone may live in a copy the min-folder read skips, so the guard treats **forgotten-in-ANY-copy as forgotten** — the fail-safe direction for erasure (roll back rather than risk resurrecting forgotten content). (2) **Sync-side self-heal**: if capture *crashes* after writing but before that rollback, the orphaned raw file is left behind — so the next `kb sync` (which holds the lock) does not merely *skip* a tombstoned KB-owned intake file, it **deletes** it and consumes its pending row. Between the in-process rollback and the crash-recovery sweep, a late capture cannot leave forgotten raw text behind.

**Session capture (`session_capture.py` / `kb session ingest`):**
"Knowledge should update from my prompts" needs a real capture path — the in-chain KBUpdateAgent only contributes info an agent *discovers during a task*, which is not the same as harvesting what you and Claude worked out in conversation. The concrete mechanism:

```bash
kb session ingest <transcript-file> --project work   # explicit
kb session ingest --last                             # most recent session; project inferred
```

1. **Project attribution is mandatory and fails closed**: explicit `--project` wins; otherwise inferred from the working directory's CLAUDE.md project mapping (the same mapping MCP tools use); if neither exists, the command **refuses** with "no project mapping — pass --project" rather than guessing. Session knowledge landing in the wrong namespace (client vs. internal) is worse than a failed ingest. The SessionEnd hook passes the mapping of the project it ran in.
2. **The full conversational transcript is the raw source** — user and assistant turns, with tool outputs/file dumps stripped by a *mechanical* filter (no LLM judgment, nothing knowledge-bearing lost). Stored as one doc per session in `_raw/prompts/`, deduplicated by transcript hash, pending-sync flag set. It then flows through the **normal pipeline** — same summarizer, same fact normalizer — like any other document. No special lossy excerpt pass: if the extraction prompt improves next quarter, re-extraction can recover facts the first pass missed, because the evidence is still there. (A `--excerpt-only` flag exists as a documented **privacy tradeoff**: it stores only the extracted excerpts, and what the extractor misses that day is unrecoverable.)
3. The envelope is stamped `source_capture_method: claude_session` — which by the provenance rules means **snippet-rank-or-lower authority and no auto-accepted DECIDED/ACTION facts**: everything from conversations enters via Needs Review. Your prompts feed the KB; they don't get to silently rewrite it.

Optional automation: a Claude Code `SessionEnd` hook (template shipped in the repo) runs `kb session ingest --last` automatically, making session contribution zero-touch for those who want it.

### Normalized Document Envelope

Output format for every ingested document:
```json
{
  "source_doc_id": "drive://1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgVE2upms",
  "source_revision_id": "0B9x...rev47",
  "source_fingerprint": "sha256:e3b0c44298fc1c14...",
  "processing_order_date": "2026-06-10",
  "processing_order_source": "content_extracted | file_metadata | email_header",
  "processing_order_confidence": "HIGH | MEDIUM | LOW",
  "document_event_date": "2026-06-10",
  "document_event_source": "content_extracted | fallback_processing_order",
  "document_event_confidence": "HIGH | MEDIUM | LOW",
  "type": "meeting_transcript | email | slide_deck | doc | snippet | prompt",
  "source_capture_method": "drive_native | fathom_api | graph_api | pasted_snippet | claude_session | agent_generated",
  "source_authenticity": "verified | asserted | unverified",
  "author_role": "decision_maker | participant | external | unknown",
  "raw_text": "... (TRANSIENT — see note below; never persisted, never logged)",
  "metadata": {
    "participants": ["bhattacharya.nilanjan@gmail.com", "sarah.chen@auditfirm.com"],
    "subject": "SOC2 Evidence Review — Q2",
    "tags": ["soc2", "cc6.1", "auditor"],
    "source_folder": "Meetings",
    "project": "work"
  }
}
```

**`raw_text` is transient by contract** — it exists only in memory during the sync pipeline run and is never written anywhere as part of the envelope: not to disk, not to logs, not to run records. Every *persisted* copy of document text has a named home that the deletion cascades already cover — the source file itself (user's Drive, under their control), `_compiled/chunks/*.jsonl` (deleted by `kb forget` step 4, rewritten by SOURCE_REPLACED step 5), and evidence quotes inside fact versions (deleted/redacted by the fact cascade). If an implementation ever needs to persist an envelope (e.g., a debug dump), `raw_text` must be stripped first — otherwise `kb forget` would have an unreachable copy. **Error messages and exceptions are a leakage surface too** — a transport or parse failure must identify the offending payload by **length + hash only**, never echo it: Fathom non-JSON/HTTP-error responses (which may stream transcript text) and the LLM extractor's malformed-reply error (the model can quote the submitted document) are scrubbed to `(<n> bytes, sha256:<prefix>)`, because those exceptions surface to stderr via the CLI.

### Named Contexts (Namespaces)

The KB supports named engagement contexts to keep client data separate:

| Namespace | Description | Drive folder |
|---|---|---|
| `work` | Your internal operations | TBD (root folder) |
| `client-a` | A client engagement (example — projects are user-defined) | TBD (placeholder) |

Every document is tagged with its project namespace. RAG searches can be scoped to a namespace, preventing one project's knowledge from leaking into another's responses. Project names are entirely user-defined in `twashta.yaml` — `work` and `client-a` here are illustrative only.

---

## 5. Layer 2: Knowledge Compilation (Karpathy / LLM-Compiled Wiki Pattern)

Claude reads raw documents and writes structured, cross-linked wiki pages. This is **not** a search index — it is a synthesized knowledge graph that reflects the current state of the world and grows with every new document.

### Epistemic Status Tagging

Every fact extracted from every document is tagged with one of six epistemic statuses:

| Status | Meaning | Example |
|---|---|---|
| `DECIDED` | Formally agreed, committed | "We will use Postgres by Q3" |
| `ACTION` | Assigned task, named owner; deadline optional | "Nilanjan to send SOC2 evidence by Friday" / "Preeti will draft the policy" |
| `PROPOSED` | Idea raised, not committed | "We could consider using Pinecone" |
| `SPECULATIVE` | Brainstorming, no plan attached | "Maybe we hire someone for this eventually" |
| `QUESTION` | Open question, unresolved | "Does PCI DSS apply to this data flow?" |
| `REJECTED` | Explicitly ruled out | "We won't use Jira" |

**Why this matters**: Meeting transcripts are full of ideas that flow freely. A `PROPOSED` idea from a Tuesday standup should never silently overwrite a `DECIDED` architectural commitment from last month. The epistemic status tagging prevents this.

### Structured Fact Model

"Contradicts an existing fact" only works if facts have identity. Free-text comparison either misses contradictions ("reviews are quarterly" vs "we review access four times a year") or overflags them. Every extracted fact is therefore normalized into a structured record:

```json
{
  "fact_id": "soc2_compliance/access_review_frequency",
  "entity": "soc2_compliance",
  "property": "access_review_frequency",
  "value": "quarterly",
  "scope": "all accounts",
  "status": "DECIDED",
  "kind": "current_state",
  "valid_from": "2026-04-03",
  "valid_to": null,
  "source_authority": "policy_doc",
  "evidence": {
    "quote": "Access reviews shall be conducted quarterly for all user accounts.",
    "char_start": 4812,
    "char_end": 4882,
    "chunk_id": "chunk_0007",
    "evidence_hash": "sha256:9f2c..."
  },
  "confidence": "HIGH",
  "supersedes": null
}
```

- **`fact_id` = entity + property** — this is the identity key. Two facts *collide* when they share a `fact_id` and `scope` but differ in `value`. Different scopes (e.g., "privileged accounts" vs "all accounts") coexist without conflict.
- **Temporal semantics**: every fact carries `kind: current_state | historical_event`, `valid_from`, and `valid_to` (null = still current). Historical events ("we signed the DPA on June 8") never conflict with anything — they are appended to the timeline. Only `current_state` facts can collide.
- **Succession is not contradiction.** Titles change, policies change, vendor status moves from `evaluating` to `signed`. When a colliding fact arrives, the normalizer classifies the relationship:
  - **Explicit succession** — the source states a change ("we're moving from quarterly to monthly", "Preeti has been promoted to lead engineer"). If the source passes the authority/confidence gate, this **auto-supersedes**: old fact gets `valid_to` = new fact's `valid_from`, stays queryable in History, event logged as `FACT_SUPERSEDED`, and the change is listed in the next digest (visible, reversible, but not blocking).
  - **Implicit collision** — the new doc simply asserts a different value with no acknowledgment that anything changed. This is a genuine potential contradiction → **HOLD** as a conflict, exactly as below.
  - **Ambiguous, or succession claimed by a low-authority source** (casual transcript, pasted snippet) → **HOLD**. Noisy sources don't get to rewrite history even when they use change language.
- **`source_authority`** ranks sources: `policy_doc` > `verified_email` > `meeting_minutes` > `transcript` > `snippet`. A transcript claim never auto-supersedes a policy-doc fact regardless of recency. Authority is not asserted by the document — it is *derived* from three recorded provenance fields:
  - `source_capture_method`: `drive_native` | `fathom_api` | `graph_api` | `pasted_snippet` | `claude_session` | `agent_generated` — how the content physically entered the system. The last two cover prompt/session ingestion and KBUpdateAgent contributions: both rank at **snippet level or lower**, and a `DECIDED`/`ACTION` fact from them is **never auto-accepted** — it always lands in Needs Review, because agent- or conversation-originated content must not silently become canonical truth
  - `source_authenticity`: `verified` (headers/metadata confirmed via API, e.g. Graph-fetched email) | `asserted` (user pasted it, content claims to be an email) | `unverified`
  - `author_role`: extracted where known (decision-maker vs participant vs external party)

  The rule that matters today: an email pasted via `feed.py` is `asserted`, so it ranks as `snippet`-level authority no matter what it claims to be — only Graph/Gmail-API-fetched mail with verified headers earns `verified_email` rank. This closes the "paste a fake decision email" hole until real email integration lands.
- **`evidence`** is structured provenance, not a free-text quote: `{quote, char_start, char_end, chunk_id, evidence_hash}`. The division of labor is deliberate: **the model emits only the verbatim quote plus ~10 words of surrounding context** (LLM-computed character offsets are brittle on long or formatted documents); **deterministic Python anchoring** then locates the quote in the normalized source text (exact match first, context-disambiguated for repeated phrases, whitespace-tolerant fallback), assigns `char_start`/`char_end`/`chunk_id`, and computes `evidence_hash = sha256(normalized_source_text[char_start:char_end])` — from canonical source offsets, **never from LLM wording**, so the deterministic `version_key` (key design, Section 10) is stable across re-extractions even if the model paraphrases differently. A quote the anchorer cannot locate is rejected and re-extracted once; persistent failures park the fact in Needs Review rather than dropping it. Conflict review (`kb conflicts --review`, option `[S]`) resolves `chunk_id` to the chunk file and shows the surrounding source context.
- **`supersedes`** links to the previous fact version after an `accept_new` resolution — this is what makes the version chain navigable from `kb history`.

The Summarizer extracts free-form facts; a normalization pass (same Haiku call) maps each onto `entity`/`property`/`value`/`scope`. Properties are drawn from a controlled vocabulary stored **in `twashta-facts` itself** — items under the reserved partition `project#__vocab__`, SK `P#<property_name>`, so vocabulary shares the table's transactional semantics, and provisional entries carry the same `review_state` attribute, making them visible to GSI-review and `list_review_items` like any other review item. `_manifest/fact_properties.json` in Drive is the exported read-only mirror. Drift protection is explicit — otherwise `access_review_frequency`, `access_review_cadence`, and `user_access_review_interval` become three separate facts and conflict detection silently misses contradictions:

- Each vocabulary entry is `{canonical, aliases[], description}`. The normalizer receives the full vocabulary (canonical + aliases) in its prompt and must map to an existing canonical name if any plausibly fits — near-misses become recorded aliases, not new properties.
- As a second guard, embedding similarity between a proposed new property name and existing canonical names is checked; above-threshold matches are auto-aliased.
- Genuinely new properties enter the vocabulary flagged `provisional` and appear in the next digest for review. `kb vocab merge <a> <b>` collapses duplicates after the fact: re-keys all facts to the surviving canonical name, records the merged name as an alias, and logs a `VOCAB_MERGED` event.

### Conflict Detection and Knowledge Override Rules

Recency alone is never a reason to override existing knowledge. Transcripts are noisy; a newer doc can easily be wrong, speculative, or discussing a hypothetical. The one carve-out from "human confirms every change": **explicit succession from a decision-grade source** — a high-authority document that *states the change itself* ("we're moving from quarterly to monthly") supersedes automatically, because the change statement is the evidence. It is still digest-visible and reversible. Everything else that touches an existing `DECIDED`/`ACTION` fact is held for your confirmation.

Conflicts are detected on the structured fact model above: two facts collide when they share a `fact_id` (entity + property) and `scope` but differ in `value`. Collisions are then classified by the normalizer into one of three rows below.

| Incoming fact | Existing KB state | Action |
|---|---|---|
| `DECIDED` / `ACTION` — no existing fact with this `fact_id` | Nothing | **AUTO-ACCEPT** if `document_event_confidence` ≥ MEDIUM and source authority ≥ meeting_minutes → `FACT_ADDED`. Otherwise → **Needs Review** + digest flag (`FACT_NEEDS_REVIEW`) |
| Collision, classified **explicit_succession** — source states the change; authority ≥ meeting_minutes and `document_event_confidence` ≥ MEDIUM | Existing `DECIDED`/`ACTION` | **AUTO-SUPERSEDE** → old fact gets `valid_to`, new fact becomes current, `FACT_SUPERSEDED` event, listed in next digest (visible, reversible — `kb history` to inspect, `kb fact revert` to undo; no conflict_id exists because a supersession is not a conflict) |
| Collision, classified **implicit_collision** — different value asserted, no acknowledgment of change | Existing `DECIDED`/`ACTION` | **HOLD** → conflicts queue, Chat notification, entity page unchanged until resolved |
| Collision, classified **ambiguous** — or succession language from a low-authority source (transcript chatter, pasted snippet) or LOW `document_event_confidence` | Existing `DECIDED`/`ACTION` | **HOLD** → noisy sources don't rewrite history even when they use change language |
| `DECIDED` / `ACTION` — collides with existing `PROPOSED` | Proposal | **AUTO-ACCEPT** (subject to the same confidence/authority gate) → decision supersedes proposal; old proposal moved to History |
| `PROPOSED` / `SPECULATIVE` | Any | **ADD** to "Open Proposals" section — never overrides anything |
| `REJECTED` | Any | **ADD** to "Open Proposals / Rejected" — informational only |
| `QUESTION` | Any | **ADD** to "Open Questions" — never overrides anything |

**No fact is ever silently overwritten.** Implicit and ambiguous collisions freeze the entity page at the last confirmed state until you resolve them — the incoming fact is held in the conflicts queue with full provenance, and the resolution workflow (Section 14) makes the update happen. Auto-superseded facts are never silent either: every one appears in the digest with a one-command revert.

### Action Materializer

Extracting "`Nilanjan to send Sarah evidence by Friday`" as an `ACTION` fact is not enough — a fact in the wiki is knowledge, not a tracked obligation. The **ActionMaterializer** runs after fact normalization, during `kb sync`, and bridges the two:

- Every **accepted** `ACTION` fact (auto-accepted via the authority gate, or promoted out of Needs Review) with an identifiable owner is materialized into `twashta-actions`. The action **type** comes from the fact, and type — not status — decides the workflow (see the action type model in Section 8): owner is you → `type: task`; owner is someone else → `type: waiting_on_other` with `owner: <slug>`. Explicit deadline → `due_date` with `due_date_source: explicit`; no deadline (taxonomy allows it — owners commit to things without dates) → `due_date` from `twashta.yaml`'s `default_action_horizon_days` with `due_date_source: default_horizon`, so the digest can phrase it honestly ("no stated deadline — surfacing after 7 days"). Both start in status `open`/`waiting` — **never** `followup_pending`, which belongs exclusively to the email-follow-up workflow ("I sent something, clock is running").
- **Action identity is the real-world obligation, not the document that mentioned it.** The same task appears in multiple sources — the transcript says "Nilanjan will send evidence," Tuesday's email repeats it. Those must be ONE action with two provenance entries, never two:
  - `action_id = act#<semantic_key>#<instance_key>` where `semantic_key = sha256(project + owner + action_verb + object + counterparty)[:16]` — *normalized obligation semantics* (the fact normalizer emits these fields for ACTION facts: who, does-what, to-what, involving-whom; document identity appears nowhere) — and `instance_key` = the `document_event_date` of the obligation's first source. The instance key exists because **the same semantic obligation legitimately recurs**: "send weekly status to Sarah" completed last week and re-assigned this week is a *new* obligation, not provenance on a closed one.
  - **Every action — materialized or prompt-created — also writes an identity marker row `aid#<semantic_key>#<action_id>` in the same transaction.** This is what makes one dedup path serve both classes: a `begins_with(act#<semantic_key>#)` read would never find ULID-keyed prompt actions, so the decision order below reads `begins_with(aid#<semantic_key>#)` instead, which resolves to *all* instances of the obligation regardless of how their canonical rows are keyed.
  - **Materialization decision order** (all lookups are a single SK `begins_with(aid#<semantic_key>#)` range read on the project partition):
    1. Any instance — any status — already lists this `source_fact_version` in provenance → **no-op** (pure re-ingestion).
    2. An **open** instance exists → compare obligation occurrences before touching it:
       - New mention has **no explicit deadline/period**, or its deadline falls within the open instance's due window → **append provenance** (corroboration — the higher-confidence deadline/context wins).
       - New mention carries an **explicit deadline or period different from the open instance's** (different week for a "weekly" obligation, a due date beyond the open one's window) → **route to review**: "same obligation, new period — second instance or correction?" Last week's still-open "send weekly status" must not swallow this week's assignment, and the system must not guess which it is.
    3. Only completed/cancelled instances exist → **create a new instance** (new `instance_key`) — a finished task does not absorb a fresh assignment.
  - `action_identity` carries an optional **`period`** field (the normalizer extracts recurrence language — "weekly", "by end of quarter" — as a period bucket) to make the step-2 comparison cheap and auditable.
  - **Provenance is a list, not identity — and the ledger is its own table.** Mutable link-state does not belong in an append-only event log, so action-source links live in **`twashta-action-sources`**: PK `project#action_id`, SK `source_ref` (a fact version for materialized provenance; synthetic `prompt#<ulid>` for prompt origins), holding `{state: linked | removed, linked_at, removed_at, removal_reason}`. Transitions are conditional — link only if the item is absent, remove only if `state = linked` — so **a timed-out caller that retries no-ops instead of double-writing** (ULID-keyed events would mint a second entry and double-increment the count). The **invariant**: `sources_count` on the action = count of `state: linked` ledger items, adjusted in the *same transaction* as each conditional transition — if the condition fails, the count adjustment doesn't happen either.
  - **Revision refresh is REMOVE + LINK, never an in-place key change** (keys are immutable): when SOURCE_REPLACED finds the new revision kept the obligation, one transaction conditionally marks the old `source_fact_version` item `removed (removal_reason: revision_replaced)`, conditionally links the new version's item, and leaves `sources_count` net unchanged (−1 +1 in the same transaction). The latest-20 cache on the action is updated in the same write.
  - The on-item `sources` list is a *cache* of the most recent active entries (latest 20 — a months-long obligation mentioned weekly must not grow one hot item toward the 400 KB limit); cascades and idempotency checks that miss in the cache read the ledger partition. `kb history --action <id>` joins the ledger (current link states) with the narrative `ACTION_SOURCE_*` timeline events in `twashta-events` (which remain pure append-only). "Last source gone → review" triggers on `sources_count` reaching 0 — trustworthy regardless of rotation, retries, or revision churn.
  - **Near-duplicate guard**: the deterministic key catches exact semantic matches; before creating a new action, the materializer also checks *open* actions with the same `owner` + `counterparty` for verb/object similarity (normalized-verb aliases + embedding similarity). Above threshold → append provenance to the existing action; ambiguous → the candidate goes to review rather than silently merging or duplicating.
  - **Within-doc distinctness**: two different obligations in one doc differ in verb/object/counterparty → different ids; two extractions that normalize identically *are* the same obligation, and collapsing them is correct.
  - **Reverse link for cascades**: each ACTION fact version stores `materialized_action_id`. Cascades follow that attribute (captured in preflight plans) — no key recomputation, no scan.
- `ACTION` facts that land in **Needs Review** (low authority, low `document_event_confidence`, `claude_session`/`agent_generated` capture) do **not** materialize until reviewed — a transcript mis-extraction must not page you on Friday. Reviewing the fact (`kb review resolve` / `resolve_review_item`) materializes it on promotion.
- **Cascade integration** — materialized actions follow their provenance, and **only lose standing when the *last* source goes**:
  - `SOURCE_REPLACED`: if the new revision contains the matching ACTION fact, the provenance entry is refreshed (new `source_fact_version`, deadline/context updated). If the new revision *dropped* the ACTION, that provenance entry is removed — and only if it was the action's **last remaining** entry does the open action move to **`status: review`** with `review_state: source_replaced` (a corroborated obligation survives losing one source). Never silently cancelled — the obligation may be real even if a doc stopped mentioning it. Completed/cancelled actions are untouched.
  - `kb forget`: the forgotten doc's provenance entries are removed (and redacted); open actions left with zero sources move to **`status: review`** with `review_state: source_forgotten` for keep-or-cancel. Completed actions keep their tombstone.
  - Moving to `status: review` saves `previous_status` (same mechanism as snooze) and **removes the item from every active digest partition** — a source-invalid obligation must not appear in "due today" or "whom to poke" while it's awaiting your keep-or-cancel decision. Resolving it (`keep`) restores `previous_status`; (`cancel`) closes it.
- Event: `ACTION_MATERIALIZED`, linking fact version, doc, and action id.

### Per-Doc Summarizer Agent (claude-haiku-4-5)

Processes each normalized document. System prompt is cached (same prompt across all documents in a batch → ~90% cost reduction via Anthropic prompt caching).

System prompt (cached):
```
You are a knowledge extraction agent for {workspace_name}. Read this document and extract 
structured facts. For each fact output:
{text, status, entities_mentioned, date_mentioned,
 evidence: {quote, context_before, context_after}}.
The quote must be VERBATIM from the document — copy it exactly, including
punctuation. context_before/context_after are ~10 words on each side to
disambiguate repeated phrases. Do NOT compute character offsets.

Workspace context: {workspace_description}
# both fields injected from twashta.yaml — e.g. "a startup focused on
# compliance, vendor management, and engineering operations"

Epistemic status taxonomy (use EXACTLY these values):
- DECIDED: explicitly agreed or committed, no ambiguity
- ACTION: assigned task with a named person; include the deadline if one is stated
- PROPOSED: idea raised but not committed or agreed
- SPECULATIVE: brainstorming or hypothetical thinking
- QUESTION: open question without a clear answer given
- REJECTED: explicitly ruled out or rejected

Rules:
1. Do NOT infer. Extract only what is stated.
2. Tag every extracted fact with EXACTLY one status.
3. Extract all named entities (people, organizations, topics).
4. For DECIDED and ACTION items: note the date if mentioned.
5. Output ONLY a JSON array — no prose.
```

Output → `twashta-kb/_compiled/summaries/{drive_file_id}_summary.json`

### Entity Page Compiler (claude-sonnet-4-6)

Maintains living wiki pages per entity. When a new summary arrives, only the entity pages that reference the document's participants/topics are re-synthesized (delta update). Full recompile is a fallback, not the default.

**Per-entity chronological replay** — delta-against-current-state is only correct when documents arrive in date order, and Drive backfills routinely violate that (you upload last quarter's minutes today). Each entity tracks `last_compiled_through` (the latest `document_event_date` already folded into its facts — event dates, not processing dates, define the fact timeline). When an incoming doc has `document_event_date` **earlier** than that watermark — or a previously processed source doc changes content — applying it against current state would let an old document supersede newer knowledge. Instead, the affected entity's fact timeline is **replayed**: all its evidence (existing fact versions + the late doc's extractions) is re-sorted chronologically and the pointer state rebuilt by re-running the normal override rules in order.

Replay cannot be one giant transaction — a long-lived entity's pointers, versions, and conflicts would blow DynamoDB's transaction item/size limits. It is **staged and chunked**:

1. **Plan**: compute the full replay outcome in memory (which pointers move, which conflicts open/close) and write a `replay_run_id` item to `twashta-sync` with the affected fact list.
2. **Execute**: each `fact_id#scope` pointer swap is its own small transaction (the same supersede/promote primitives as live processing), tagged with the `replay_run_id`.
3. **Complete**: only after every pointer swap, vector update, and wiki-recompile queue entry lands is the replay item marked `complete`. A crashed replay is resumable — the run item records which facts are done, and re-running the plan is idempotent because each swap conditions on the pointer's expected state.

Mid-replay reads are safe in the same way `recompile_pending` is: each individual fact is always in a valid state, but the *set* may still shift until the run completes. The state is surfaced everywhere reads happen, not just `kb status`: `get_entity` and `search_kb` responses carry `replay_in_progress: true` for affected entities (the retrieval layer checks active replay-run items in `twashta-sync`), and agent prompts instruct caveating any conclusion that hinges on a mid-replay entity. Supersessions/conflicts produced during replay flow through the same events/queues as live processing — a backfill can still surface conflicts for review, it just can't silently rewrite the present.

**Entity types:**

- **People**: `twashta-kb/wiki/people/sarah_chen.md` — role, decisions she was party to, action items she owns, recent communications
- **Topics**: `twashta-kb/wiki/topics/soc2_compliance.md` — current control status, open items, auditor request history, pending responses  
- **Orgs**: `twashta-kb/wiki/orgs/qa_auditor_firm.md` — all correspondence, open evidence requests, response cadence
- **Decisions**: `twashta-kb/wiki/decisions/2026-Q2.md` — chronological decision log, `DECIDED` items only

**Entity page structure (every page):**
```markdown
# [Entity Name]
**Type**: person | topic | org | decision
**Last updated**: 2026-06-11
**Source docs**: [drive://..., ...]
**Namespace**: internal | client-a

## Current State
<!-- DECIDED and ACTION items only — these are facts -->
...

## Open Proposals
<!-- PROPOSED and SPECULATIVE — clearly labeled as not commitments -->
...

## Open Questions
<!-- QUESTION items — unresolved as of last update -->
...

## Needs Review
<!-- Two kinds of held items, both surfaced via Chat + digest: -->
<!-- 1. Conflicts: newer info collides with a prior DECIDED fact -->
<!-- 2. Unverified: DECIDED facts from low-confidence/low-authority sources -->
...

## History
<!-- Chronological timeline of all extracted facts, all statuses -->
...
```

### graphify Integration

**graphify is an optional enrichment, not a dependency** — the repo goal is clone-and-run, and graphify is a local Claude Code skill (`~/.claude/skills/graphify/`) that cloners won't have. `kb sync` probes for it at startup:

- **Present** (`graphify.enabled: auto|true` in `twashta.yaml`): it runs as the structural graph layer — entity extraction, edge confidence tagging, community detection, cross-link suggestions feeding the Entity Page Compiler. **Cloud-native constraint preserved**: graphify is fed only the *normalized exported text of changed docs* from the current sync batch (the same per-doc text the chunker already produced — small and incremental), never a bulk download of the Drive tree. If a full-corpus graph rebuild is ever wanted, it streams per-doc text through the same staging path; there is no "sync the Drive folder locally" mode.
- **Absent**: the pipeline runs without it. Entity pages are still built — entities come from the Summarizer's extraction, cross-links from shared fact participation. What degrades is community/cluster views and graph-topology cross-links; nothing functional breaks, and sync logs `graphify: not found — running without graph enrichment`.

When present, the division of labor:

- **graphify**: produces graph topology (nodes, edges, clusters, base wiki articles)
- **Entity Page Compiler**: enriches those articles with epistemic status, conflict detection, and structured sections

Run order within `kb sync`: `graphify` first (structural) → Entity Page Compiler second (semantic enrichment).

---

## 6. Layer 3: RAG / Retrieval

### Embedding Model

**Voyage AI `voyage-3-large`** — Anthropic's recommended partner. Best recall on enterprise long-form prose (contracts, transcripts, compliance docs). The `input_type` parameter distinguishes document embeddings from query embeddings, meaningfully improving retrieval precision.

```python
import voyageai
vo = voyageai.Client(api_key=os.environ["VOYAGE_API_KEY"])

def embed_documents(texts: list[str]) -> list[list[float]]:
    result = vo.embed(texts, model="voyage-3-large", input_type="document")
    return result.embeddings

def embed_query(query: str) -> list[float]:
    result = vo.embed([query], model="voyage-3-large", input_type="query")
    return result.embeddings[0]
```

### Vector Store: Pinecone (Serverless)

**Why Pinecone over ChromaDB**: ChromaDB is excellent for local dev but can corrupt on unclean shutdown. Pinecone is fully managed, serverless, and uses a stateless REST client — no local state to manage. The free tier covers the full MVP.

**Index structure:**

Namespaces are generated **per project from `twashta.yaml`** — every project gets the same three namespaces, so isolation is structural, not a hand-maintained list:

| Pinecone Namespace pattern | Content | Metadata filters |
|---|---|---|
| `wiki-{project}` | Wiki article chunks | entity_type, entity_id, status, date |
| `summaries-{project}` | Per-doc summary chunks | source_doc_id, doc_type, date, participant slugs |
| `raw-{project}` | Raw document chunks (fallback) | source_doc_id, doc_type, date, chunk_id, text_ref |

**Pinecone stores no document text** — metadata is IDs only (PII rule, Section 15). Chunk text lives in Drive under a per-doc directory, **revision-addressed**: `_compiled/chunks/{sha256(source_doc_id)[:16]}/{sha256(revision)[:12]}.jsonl` (filesystem-safe hash slugs — `source_doc_id` itself is a `drive://...` URI; the manifest entry maps doc → the *current revision's* chunk file). One line per chunk, keyed by `chunk_id`; each Pinecone match carries `text_ref` = chunk file + chunk_id, and retrieval resolves matches to text with one Drive read per doc (chunks of the same doc batch into a single fetch). **Revision-addressing is what keeps hydration consistent during a sync**: a SOURCE_REPLACED writes the new revision's file in pass 1 and the manifest pointer advances in pass 2; the old revision's file is retired only *after* that pointer is persisted, so a concurrent reader resolving a `text_ref`/manifest snapshot never lands on new-revision text under an old entry, nor on a just-deleted file. `kb forget` wipes the whole per-doc directory, so every revision (and any orphan a crashed sync left) is a reachable deletion surface. Summary and wiki chunks resolve the same way to their `_compiled/summaries/` and `wiki/` files.

For the two example projects this yields `wiki-work`, `summaries-work`, `raw-work`, `wiki-client-a`, `summaries-client-a`, `raw-client-a`. Creating a new project via `kb new-project` provisions its namespaces automatically. Namespace-scoped search ensures one project's context never appears in another project's queries — the only cross-namespace read is the explicit parent-inheritance path (sub-project queries its parent's namespaces at reduced weight).

### Hybrid Search

Retrieval must work identically from the Mac CLI and the App Runner MCP server — a local keyword index would leave remote queries semantic-only. So keyword search lives in Pinecone too, as **hybrid sparse-dense vectors**: each chunk is upserted with both its Voyage dense embedding and a sparse keyword vector. One store, one query path, every caller gets the same results.

One subtlety: classic BM25 weights depend on corpus-wide IDF statistics, which change as documents are added — naively that would mean re-encoding every sparse vector on every sync. The design avoids that: sparse weights use **per-document term frequencies only** (TF-normalized), with IDF folded in at *query* time from a small term-frequency dictionary kept in DynamoDB and updated incrementally on each ingest. Stored vectors never go stale; only the query-side weighting drifts, and it drifts correctly because the dictionary is always current. (If retrieval quality ever demands stored-side IDF, a full sparse re-encode is a one-command rebuild, triggered manually — not part of routine sync.)

```python
def hybrid_search(
    query: str,
    namespace: str = "wiki-work",
    top_k: int = 20,
    alpha: float = 0.6,          # dense vs sparse blend
    date_weight: float = 0.15,
) -> list[Chunk]:
    dense = embed_query(query)
    sparse = sparse_encode(query)          # same encoder used at indexing time
    hits = pinecone.query(
        vector=scale(dense, alpha),
        sparse_vector=scale(sparse, 1 - alpha),
        top_k=top_k,
        namespace=namespace,
    )
    for item in hits:
        item.score *= (1 + date_weight * recency_factor(item.metadata["date"]))
    return sorted(hits, key=lambda x: x.score, reverse=True)[:top_k // 2]
```

### Retrieval Trust Tiers

One hybrid query path, but the sources are **not equal** — a recent noisy transcript chunk must never outweigh canonical state just because it's semantically close and recent. Context assembly is tiered:

| Tier | Source | Role in the context package |
|---|---|---|
| 0 | **`twashta-facts` (DynamoDB, `CURRENT#` pointer items)** | **Canonical.** For every entity the intent classifier identifies, current facts are fetched directly — not via vector search. Always present, budget-protected, and immediately consistent (reflects conflict resolutions before any page recompile) |
| 1 | `wiki-{project}` | **Narrative projection.** Human-readable synthesis of Tier 0 plus history/context — used for prose context, found via vector search. May lag Tier 0 briefly (`⟳ recompile pending`); on any disagreement, Tier 0 wins and the agent is told so |
| 2 | `summaries-{project}` | **Supporting.** Extracted, epistemic-tagged facts — included with their status labels (`PROPOSED`, `QUESTION`, etc.) |
| 3 | `raw-{project}` | **Evidence only.** Raw chunks enter the context labeled `[UNVERIFIED SOURCE EXCERPT]` and agents are instructed they may cite them as evidence but never state them as fact unless Tier 0/1/2 corroborates |

**Entity-expansion second pass** — Tier 0 must not depend solely on the intent classifier spotting every entity. Assembly runs in two passes: (1) fetch `twashta-facts` for classifier-identified entities + run the vector search; (2) extract entity slugs from the *metadata of the vector hits* (every chunk carries its entities), fetch `twashta-facts` for any newly discovered entities, then assemble the final package. An entity the classifier missed but the corpus surfaces still gets its canonical facts into context — lower tiers can supplement Tier 0, never replace it.

Recency reranking applies *within* a tier, never across tiers. The Draft and Research agent prompts enforce the labels: any claim in an output that rests solely on Tier 3 must be flagged ("the June 11 transcript suggests X, but this is not confirmed in the knowledge base").

### Context Budget Manager

Retrieved chunks are scored and trimmed to fit a **per-surface budget** from `twashta.yaml`'s `context_budgets` — brief 12k, triage 30k, investigation 90k, with `kb ask`/general retrieval defaulting to 60k. Every budget leaves ample room for system prompt, user message, and a full response within claude-sonnet-4-6's 200K window (1M context is available, but bounded retrieval is the practical sweet spot for coherent synthesis — and the budgets are the product's altitude control: a brief is tight, an investigation is deep, neither is unbounded).

---

## 7. Layer 4: Agent Chains

The agent chain uses a **two-phase orchestration pattern**: a Tactician agent plans the work, then a pool of specialist Vector agents executes the task list (up to 4-wide parallel for tasks without dependencies). Independent tasks don't block each other; tasks with `depends_on` wait for their prerequisite and are skipped (loudly) if it failed — a tracking action must never be created for a draft that doesn't exist, and vice versa.

### Orchestration Flow

```
User Prompt (text or structured)
    ↓
Intent Classifier (claude-haiku-4-5, ~1s)
    → {intent, entities, context_query, urgency, requires_draft, cadence_days}
    ↓
Retrieval Agent (inline, ~5s)
    → Pinecone hybrid search → wiki article fetch → graphify MCP query
    → context_package assembled (≤60k tokens)
    ↓
Tactician Agent (claude-sonnet-4-6, adaptive thinking, ~8s)
    → reads intent + context_package
    → plans task list for Vector agents
    → emits: [{agent_type, input, dependencies}, ...]
    ↓
Vector Pool — up to 4-wide parallel
    → DraftAgent       stages email draft via DraftStore (the single
                       persistence path — see Draft Format)
    → CadenceAgent     adds entry to twashta-actions (DynamoDB)
    → FactCheckAgent   verifies claim against KB, returns citation
    → KBUpdateAgent    submits newly discovered info into the ingestion
                       pipeline as a normalized envelope (type: prompt) —
                       it goes through the summarizer, fact normalizer,
                       conflict detector, and event log like any document.
                       No agent ever mutates entity pages directly.
    ↓
Output Formatter (claude-haiku-4-5, ~2s)
    → terminal summary
    → Google Chat webhook notification (if draft ready / conflict found)
```

### Intent → Chain Mapping

| Input | Intent | Chain |
|---|---|---|
| "What has the auditor asked about CC6.1?" | RESEARCH | Retrieval → Research Agent → cited brief |
| "Draft a reply to Sarah about access review" | EMAIL_DRAFT | Retrieval → Tactician → DraftAgent → CadenceAgent (sequenced — action links the draft) |
| "Remind me to follow up in 3 days" | TASK_CREATE | Tactician → CadenceAgent |
| "Did we decide to use Postgres or MySQL?" | FACT_CHECK | Retrieval → FactCheckAgent → citation |
| "What's due today?" | DIGEST | CadenceAgent queries twashta-actions (GSI-due) → digest |

### Complete Example: Email Draft

**Input**: `"Draft a response to Sarah Chen about CC6.1 access review evidence"`

```
t=0s   Intent Classifier (haiku-4-5)
       → {intent: EMAIL_DRAFT, entities: ["Sarah Chen", "CC6.1"],
          context_query: "CC6.1 access review evidence auditor request",
          requires_draft: true, requires_cadence: true, cadence_days: 3,
          recipient_hints: ["sarah.chen@auditfirm.com"]}

t=1s   Retrieval Agent
       → Tier 0: twashta-facts for sarah_chen + cc6_1 + qa_auditor_firm
       → Pinecone query on "wiki-work": top 10 chunks
       → Wiki articles fetched: soc2_compliance.md, qa_auditor_firm.md
       → context_package: 22k tokens

t=6s   Tactician Agent (adaptive thinking)
       → Plan: [
           {agent: DraftAgent,   input: context_package},
           {agent: CadenceAgent, input: {recipient: "sarah.chen@...", days: 3},
            depends_on: DraftAgent}      ← sequenced, NOT parallel: the action
         ]                                 must link the draft it tracks

t=14s  DraftAgent (sonnet-4-6, ~15s):
         → reads access-review-policy.pdf summary, Q2 auditor call transcript
         → produces: twashta-kb/_actions/drafts/2026-06-11-cc6-access-review.md
         → includes YAML front matter, reviewer notes, source citations
t=29s  CadenceAgent (haiku-4-5, ~3s) — runs only after the draft exists:
         → creates action in awaiting_send with related_draft = the draft path
           (cadence_days: 3 stored; clock starts at kb mark-sent)
         → if this step FAILS after the draft was written, the failure is
           loud: output reports "draft created but UNTRACKED", and sync
           reconciliation repairs it (below)

t=32s  Output Formatter
       → terminal: "Draft ready at twashta-kb/_actions/drafts/2026-06-11-cc6-access-review.md"
       → Google Chat webhook: "📋 Email draft ready for review | CC6.1 Access Review → Sarah Chen"
       → "⏰ Follow-up armed: 3 days after you mark it sent (kb mark-sent)"
       → "REVIEW REQUIRED — email was NOT sent"

Total: ~34 seconds | Cost: ~$0.15–0.25 with prompt caching
```

**Draft↔action reconciliation**: the pair can still diverge across crashes (draft written, action write lost — or an action whose `related_draft` file was deleted by hand). Every `kb sync` reconciles: drafts in `_actions/drafts/` with no referencing action are reported as **untracked drafts** in the digest (with a one-command fix: `kb track-draft <path>`); actions whose `related_draft` is missing are flagged `draft_missing` for review. Divergence is detected within one sync, never silently accumulated.

### Draft Format

Drafts are not only emails: the same store handles every staged artifact the Comms and Chief-of-Staff roles produce — agendas, talking points, status updates, follow-up plans. Non-email artifacts carry `artifact: agenda | talking_points | status_update | note` front matter instead of `to`/`cc`, and skip the send-related state machine (no `awaiting_send` — they're done when you've used them).

**One persistence path, no exceptions**: every draft — CLI `kb draft`, the DraftAgent in agent chains, MCP `stage_draft` — goes through the single `DraftStore.stage_draft()` implementation. That is where the staleness rules live (the `kb_stale_warning` stamp and the `block_stale_drafts_hours` refusal for high-stakes drafts), where the YAML front matter is generated, and where the draft is registered for draft↔action reconciliation. Nothing writes files into `_actions/drafts/` directly — a local code path that bypassed DraftStore would silently bypass the staleness guardrails too.

Every staged draft follows this format:
```markdown
---
status: DRAFT — REVIEW BEFORE SENDING
created: 2026-06-11T14:15:00Z
to: [sarah.chen@auditfirm.com]
cc: [bhattacharya.nilanjan@gmail.com]
subject: "RE: SOC2 Evidence — CC6.1 Access Review"
urgency: high
cadence_days_after_send: 3   # follow-up due date set when marked sent
project: work
---

## Reviewer Notes
Drafted from: access-review-2026-Q2.pdf, Q2-auditor-call-transcript.md,
wiki/orgs/qa_auditor_firm.md.

Sarah's specific CC6.1 request was identified in the June 3 email thread.
The access review evidence from Q2 covers the quarterly period she requested.

## Proposed Email

**To:** sarah.chen@auditfirm.com
**Subject:** RE: SOC2 Evidence — CC6.1 Access Review

Dear Sarah,

[Body drafted from retrieved knowledge base context]

Best regards,
Nilanjan Bhattacharya

## Source Citations
- access-review-2026-Q2.pdf (drive://1Bxi...)
- 2026-06-03-auditor-call-transcript.md (fathom://...)
- wiki/topics/soc2_compliance.md
- wiki/orgs/qa_auditor_firm.md
```

---

## 8. Layer 5: Cadence Tracker

### Data Model

**Authoritative store: DynamoDB `twashta-actions`** (conditional writes — Mac and MCP server both mutate). `twashta-kb/_manifest/pending_actions.json` is the read-only Drive mirror exported at each sync.

### Action Types — type decides the workflow, status tracks position within it

| Type | Meaning | Statuses | Digest behavior when due |
|---|---|---|---|
| `email_follow_up` | You sent (or will send) an email and need to chase a response | `awaiting_send → followup_pending → draft_ready → completed/cancelled` | Generate the follow-up draft |
| `task` | Something *you* must do (often materialized from an ACTION fact) | `open → completed/cancelled` | Listed in the due-today todo section — no draft generated |
| `reminder` | A prompt-created nudge ("remind me Friday") | `open → completed/cancelled` | Listed in the due-today todo section |
| `waiting_on_other` | Someone else owes you something (materialized from ACTION facts with another owner) | `waiting → completed/cancelled` | Listed under "whom to poke", with an *offered* nudge draft (`kb draft --poke action_id`) — never auto-generated |

Any type can pass through `snoozed` (user-deferred) or `review` (cascade-flagged: source replaced/forgotten — see Action Materializer). Both park the item out of active digest partitions and restore `previous_status` on resolution. `followup_pending` exists **only** in the email workflow — a materialized task must never trigger follow-up-draft generation.

Item shape:

```json
{
  "action_id": "act#9f2c1a... (deterministic for materialized) | ULID (prompt-created)",
  "type": "email_follow_up | task | reminder | waiting_on_other",
  "status": "awaiting_send",
  "project": "work",
  "version": 3,
  "created_at": "2026-06-11T14:15:00Z",
  "action_event_date": "2026-06-10",
  "owner": "self | <entity-slug>",
  "cadence_days_after_send": 3,
  "sent_at": null,
  "due_date": null,
  "recipient": "sarah.chen@auditfirm.com",
  "recipient_org": "QA Auditor Firm",
  "subject": "CC6.1 access review evidence confirmation",
  "context": "Evidence draft staged June 11. Not yet sent.",
  "related_draft": "twashta-kb/_actions/drafts/2026-06-11-cc6-access-review.md",
  "related_wiki": ["twashta-kb/wiki/orgs/qa_auditor_firm.md"],
  "sources": [{"source_doc_id": "...", "source_fact_version": "...", "date": "..."}],
  "sources_count": 1,
  "action_identity": {
    "owner": "self",
    "verb": "send",
    "object": "access review evidence",
    "counterparty": "sarah_chen",
    "period": null,
    "instance_key": "2026-06-10"
  },
  "review_state": null,
  "flagged_at": null,
  "due_date_source": "explicit | default_horizon | computed_at_mark_sent",
  "priority": "high",
  "snoozed_until": null,
  "previous_status": null,
  "snooze_history": [],
  "completed_at": null
}
```

`owner` is `self` for email follow-ups, tasks, and reminders; an entity slug for `waiting_on_other` (filtering "whom to poke" = the `project#waiting` GSI-due partition — no extra index needed, the type/status pair already separates them). `action_identity` is computed and persisted for **every** action — prompt-created ones included (`kb agent "track that Sarah owes me the evidence"` runs the same normalizer over the prompt). Their `action_id` stays a ULID, but identity is what dedup runs on: a prompt-created reminder and a later transcript-extracted ACTION for the same obligation meet through the same decision order — exact semantic match with an open instance appends provenance (`source_capture_method: claude_session`), ambiguous similarity goes to review — instead of becoming duplicate todos. `sources` is populated for materialized provenance and prompt origins alike — prompt origins get a synthetic ledger key (`prompt#<ulid>`, see `twashta-action-sources` key design) since they have no fact version; the same conditional link/remove semantics and `sources_count` accounting apply. Cascades set `status: review` + `review_state` + `flagged_at` (previous_status saved) — the item leaves all active digest partitions and surfaces via `list_review_items` (one range read on `project#review`).

Snoozing sets `status: snoozed`, `snoozed_until`, and `previous_status` (what to restore to); `due_sort` in GSI-due becomes `snoozed_until`, so due snoozes surface in the same range-read pattern as due follow-ups. The digest queries `project#snoozed` with `due_sort <= today` and restores each to its `previous_status` — snoozed items can defer, never disappear.

For `email_follow_up`, `due_date` is **null until `kb mark-sent` fires** — computed then as `sent_at + cadence_days_after_send`, status moving to `followup_pending`. `task`/`reminder`/`waiting_on_other` carry their `due_date` from creation. Follow-up templates (`AUDITOR_FOLLOW_UP`, `VENDOR_FOLLOW_UP`, `GENERAL_FOLLOW_UP`) live in `twashta.yaml`, not per-item.

### Status Machine (email_follow_up workflow)

A follow-up clock must never start before the email actually goes out — otherwise the digest fills with "follow up on the evidence you sent" for drafts you reviewed and never sent.

```
awaiting_send   draft staged, NOT sent — no due date running.
                Digest shows it as "unsent draft", not as a follow-up.
    ↓ kb mark-sent action_001 [--sent-date 2026-06-12]
followup_pending  sent — due_date computed as sent_date + cadence_days
    ↓ (due date arrives, kb sync generates follow-up draft)
draft_ready     follow-up draft staged for review
    ↓
completed | snoozed | cancelled
```

The other types are simpler: `task`/`reminder` run `open → completed/cancelled`, `waiting_on_other` runs `waiting → completed/cancelled`; all can detour through `snoozed`.

`kb mark-sent` is the manual trigger today; when Microsoft Graph / Gmail access lands, send-state detection (draft disappeared from drafts folder / message in Sent) can set it automatically. Mark-sent also runs **signal reconciliation**: matching `active` `signal#` rows (e.g. "thread needs a response") become `resolved` with `covered_by` — the sent reply is what covers them. Reminders ("remind me to X by Friday") are `type: reminder`, created in `open` with their `due_date` — no email gates them.

**Capturing what was actually sent**: you will often edit a staged draft before sending — the KB must learn the real message, not the draft. `kb mark-sent action_001 --actual-body <file>` (or paste via stdin) ingests the sent text through the normal pipeline as type `email`, capture method `pasted_snippet`, linked to the action and the original draft. Without `--actual-body`, the command asks: `"Was the draft sent as-is? (Y = ingest draft text as sent / N = paste actual body)"`. When real email integration lands, the sent message is fetched and ingested automatically with `verified` authenticity. Either way, the entity pages and future drafts reflect what was actually communicated.

### Daily Digest (Part of `kb sync`, run manually)

The digest branches **by action type** — only email follow-ups generate drafts:

1. `project#snoozed`, `due_sort <= today` → restore each to its `previous_status` (runs first so a due snooze is processed in the same digest)
2. `project#followup_pending`, `due_sort <= today` (**email_follow_up only** by construction) → for each: retrieve context (Tier 0 facts + Pinecone + wiki), generate the follow-up draft from the item's template, save to `_actions/drafts/`, conditional-write `followup_pending → draft_ready`
3. `project#open`, `due_sort <= today` (`task` + `reminder`) → the **due-today todo list** — listed, never drafted
4. `project#waiting`, `due_sort <= today` (`waiting_on_other`) → the **"whom to poke"** list, each with an offered `kb draft --poke <id>` nudge command — never auto-generated
5. `project#awaiting_send` (due_sort = created_at, oldest first) → **unsent drafts** (a nudge, never a follow-up)
6. Include **active missed signals** (scored into the ranked sections by signal type — risk/drift signals feed `risk_severity`, response-needed signals feed `urgency`), unresolved conflicts, Needs Review items (facts *and* cascade-flagged actions), `FACT_SUPERSEDED` and `SIGNAL_REOPENED` events since the last digest, and reconciliation findings (untracked drafts, `draft_missing` actions)
7. Write `twashta-kb/logs/YYYY-MM-DD_digest.md` — human-readable briefing — and send the summary to Google Chat

---

## 9. Google Drive Knowledge Store Layout

```
twashta-kb/
│
├── _raw/                                 ← DROP ZONE — anything you put here gets ingested
│   ├── transcripts/                      ← Fathom exports (.md, .txt, .pdf)
│   ├── emails/                           ← Forwarded email threads (pasted via feed.py)
│   ├── slides/                           ← PDFs, PPTX
│   ├── soc2/                             ← SOC2 compliance artifacts
│   │   ├── access-review-2026-Q2.pdf
│   │   ├── vendor-dpa.docx
│   │   ├── hr-security-policy.pdf
│   │   └── [more compliance docs]
│   ├── client-a/                        ← client engagement (namespace: client-a)
│   │   └── [client docs — isolated]
│   ├── prompts/                          ← session excerpts via kb session ingest (or SessionEnd hook)
│   └── misc/                             ← Anything else
│
├── _compiled/                            ← AGENT OUTPUTS — do not edit manually
│   ├── graphify-out/                     ← graphify skill structural output (optional)
│   │   ├── graph.json
│   │   ├── communities.json
│   │   └── wiki/                         ← base wiki articles (pre-enrichment)
│   ├── chunks/                           ← raw chunk text, one .jsonl per doc (hash-slug filename)
│   │   └── {sha256(source_doc_id)[:16]}.jsonl
│   └── summaries/                        ← Per-doc structured summaries
│       └── {drive_file_id}_summary.json
│
├── wiki/                                 ← Living entity pages (LLM-compiled, do not edit manually)
│   ├── people/
│   │   ├── sarah_chen.md                 ← Auditor: all comms, requests, agreements
│   │   ├── nilanjan_bhattacharya.md
│   │   ├── preeti_agarwal.md
│   │   └── gaurav_singal.md
│   ├── topics/
│   │   ├── soc2_compliance.md            ← Current status, open controls, evidence map
│   │   ├── vendor_management.md
│   │   ├── engineering_ops.md
│   │   └── performance_reviews.md
│   ├── orgs/
│   │   ├── qa_auditor_firm.md            ← All correspondence, open evidence requests
│   │   ├── cloudflare.md
│   │   └── [other vendors/clients]
│   └── decisions/
│       └── 2026-Q2.md                    ← Chronological DECIDED-only log
│
├── _actions/                             ← REQUIRES HUMAN REVIEW BEFORE ACTING
│   └── drafts/
│       └── YYYY-MM-DD-{subject}.md       ← Staged email drafts, never auto-sent
│
├── _manifest/                            ← System metadata (written by agents, do not edit)
│   ├── processed_docs.json               ← Idempotency manifest
│   ├── pending_actions.json              ← Cadence tracker (read-only mirror of twashta-actions)
│   └── conflicts.json                    ← Conflicts queue (read-only mirror of twashta-conflicts)
│
└── logs/
    ├── YYYY-MM-DD_digest.md              ← Daily morning briefing
    └── run_YYYY-MM-DDTHH-MM.log          ← Ingestion/compilation run logs
```

---

## 10. Knowledge Versioning & Audit Trail

Every change to any piece of knowledge in the KB is recorded in an append-only event log. Nothing is ever silently overwritten — there is always a trail showing what changed, when, from which source, and (for conflicts) who resolved it and why.

### Event Log

**Authoritative store: DynamoDB `twashta-events`** (append-only items, unique sort keys — see Operational State & Concurrency below). Each `kb sync` exports a human-readable mirror to `twashta-kb/_manifest/knowledge_events.jsonl` — one JSON object per line, readable and diffable in Drive, but a **read-only mirror**, never written directly.

```jsonl
{"ts":"2026-06-11T08:05:22Z","event":"FACT_ADDED","entity":"wiki/topics/soc2_compliance.md","fact":"Access reviews conducted quarterly","status":"DECIDED","source":"hr-security-policy-v2.pdf","conflict_id":null,"resolved_by":null,"note":null}
{"ts":"2026-06-11T14:10:03Z","event":"FACT_HELD","entity":"wiki/topics/soc2_compliance.md","fact":"Access reviews conducted monthly","status":"DECIDED","source":"2026-06-11-auditor-call.md","conflict_id":"conflict_001","resolved_by":null,"note":"Contradicts existing DECIDED fact from 2026-04-03"}
{"ts":"2026-06-12T09:22:11Z","event":"CONFLICT_RESOLVED","entity":"wiki/topics/soc2_compliance.md","conflict_id":"conflict_001","action":"keep_old","resolved_by":"nilanjan","note":"Auditor was discussing a future proposal, not a committed policy change"}
{"ts":"2026-06-12T09:22:11Z","event":"FACT_DISCARDED","entity":"wiki/topics/soc2_compliance.md","fact":"Access reviews conducted monthly","source":"2026-06-11-auditor-call.md","conflict_id":"conflict_001","note":"Re-tagged SPECULATIVE in source summary"}
```

### Event Types

| Event | Meaning |
|---|---|
| `FACT_ADDED` | New fact accepted into KB — no prior fact existed on this topic |
| `FACT_HELD` | Incoming fact conflicts with existing DECIDED/ACTION — held pending resolution |
| `FACT_UPDATED` | Existing fact updated after `accept_new` resolution |
| `FACT_DISCARDED` | Incoming fact discarded after `keep_old` resolution; re-tagged SPECULATIVE in source |
| `FACT_SPLIT` | Both facts kept after `both_valid` resolution, with context note |
| `CONFLICT_RESOLVED` | User resolved a conflict — action, resolver, and note recorded |
| `ENTITY_CREATED` | New entity page created |
| `ENTITY_RECOMPILED` | Entity page re-synthesized after new summaries |
| `SUMMARY_ADDED` | New per-doc summary added |
| `DOC_INGESTED` | Document processed through ingestion pipeline |
| `FACT_SUPERSEDED` | Explicit succession auto-accepted — old fact closed with `valid_to`, new fact current |
| `FACT_NEEDS_REVIEW` | New fact from low-confidence/low-authority source — parked, not in Current State |
| `ACTION_MARKED_SENT` | User ran `kb mark-sent` — follow-up clock started |
| `SYNC_DETECTED` | Drive change detection flagged new/changed files pending ingestion |
| `VOCAB_MERGED` | Two fact properties merged via `kb vocab merge` — facts re-keyed |
| `DOC_FORGOTTEN` | Document erased via `kb forget` — tombstone, content removed |
| `REVIEW_EXPIRED` | A SPECULATIVE low-importance review item auto-expired after `review_expiry_days` — recoverable from this event |
| `SIGNAL_REOPENED` | A resolved signal's covering object was cancelled/invalidated and the condition re-evaluated as still true — back to `active`, surfaces in the next brief |
| `SOURCE_REPLACED` | A processed doc's content changed — old-revision facts deactivated, conflicts closed, chunks deleted, entities replayed |
| `ACTION_MATERIALIZED` | An accepted ACTION fact became a tracked item in twashta-actions |
| `ACTION_SOURCE_LINKED` | Narrative audit event, emitted *after* a link transition in `twashta-action-sources` — the ledger transition is the authority, never this event |
| `ACTION_SOURCE_REFRESHED` | Narrative audit event, emitted after a revision-refresh (REMOVE old + LINK new) ledger transaction |
| `ACTION_SOURCE_REMOVED` | Narrative audit event, emitted after a remove transition; `sources_count` was already adjusted by the ledger transaction itself |

### Querying the Audit Trail

```bash
# What changed in the last 7 days?
kb history --days 7

# Full history for a specific entity:
kb history --entity wiki/topics/soc2_compliance.md

# What happened to conflict_001?
kb history --conflict conflict_001

# Full provenance history of an action (including rotated-out sources):
kb history --action act#9f2c1a...#2026-06-10

# Show all facts that were ever held or discarded (didn't make it into KB):
kb history --event FACT_HELD FACT_DISCARDED

# Output (table format):
# TIMESTAMP             EVENT              ENTITY                       SOURCE
# 2026-06-12 09:22      CONFLICT_RESOLVED  soc2_compliance.md           nilanjan (keep_old)
# 2026-06-11 14:10      FACT_HELD          soc2_compliance.md           auditor-call.md
# 2026-06-11 08:05      FACT_ADDED         soc2_compliance.md           hr-security-policy-v2.pdf
```

### Change Detection: Drive `changes` API → Pending Sync Flag

**The automation model, stated once (single source of truth):**

| Step | Where it runs | Trigger |
|---|---|---|
| Change *detection* | App Runner (always-on) | Drive push notification, with polling fallback |
| Change *awareness* | Google Chat + MCP server | Immediate — you know within minutes that new files exist |
| LLM *ingestion* (summarize, compile, embed) | Your Mac via `kb sync` | Manual by default; optional `launchd` schedule (e.g. nightly when Mac is awake); optional EC2 runner in Phase 4+ if you later want fully unattended ingestion |

Detection is automatic and near-real-time; ingestion is deliberate. There is no "zero-touch ingestion" unless you opt into the scheduled runner — the system never claims otherwise.

**The product mode, stated explicitly: manual-safe by default, with freshness guardrails — and scheduled sync as a first-class, one-command upgrade, not a footnote.**

- **Freshness guardrail**: `twashta.yaml` sets `max_staleness_hours` (default 48). If detected changes sit unprocessed past that threshold, the Chat nudge escalates from the one-time "⚡ files detected" to a daily "⚠️ KB is N days stale — M files pending, run kb sync", and every MCP retrieval response carries `kb_stale: {pending_files: M, oldest_detected: ...}` so agents themselves tell you mid-conversation that answers may be missing recent data. Stale knowledge is loud, never silent.
- **Staleness is *enforced* for outward-facing output, not just surfaced.** A passive "answers may lag" is not enough when the output is an auditor or client email. When `kb_stale` is set: DraftAgent and FactCheckAgent **must** stamp it into the artifact — the draft's YAML front matter gains a `kb_stale_warning: {pending_files, oldest_detected}` block and the Reviewer Notes open with "⚠️ Drafted against a stale KB — N files pending since <date>." And when staleness exceeds `block_stale_drafts_hours` (default 72) **and** the draft is high-stakes (external recipient, or any `client: true` project), `stage_draft` refuses with a clear error — `"KB is N hours stale with M files pending; run kb sync first, or pass allow_stale: true to override"`. The override is per-call and logged. You can always send a stale draft — but never unknowingly.
- **Scheduled sync is first-class**: `kb schedule enable` installs the launchd job (Mac) from a template shipped in the repo — one command, not a DIY exercise; `kb schedule enable --ec2` provisions the always-on runner for guaranteed unattended freshness. Both honor the global sync lock and run under `LLM_PROVIDER_SCHEDULED` (anthropic_api by default — see the presence-based provider rule, Section 16).

**How detection actually works** (Drive's push API is channel-based and does not deliver file lists in the notification):

1. **Setup**: call `changes.getStartPageToken`, then `changes.watch` to register a notification channel pointing at the App Runner webhook URL, **with a freshly minted random channel token** (Drive echoes it on every notification — the webhook's auth credential, since push notifications can't carry our bearer token). Persist `{channel_id, resource_id, channel_token, page_token}` in **DynamoDB `twashta-sync`** (authoritative — App Runner and Mac both read/write this state, so it cannot live in a Drive JSON file).
2. **On notification**: Drive POSTs an opaque ping (headers only — no file details). The webhook handler calls `changes.list` with the stored page token to get the actual changed files, filters them to the configured source folders, advances and persists the new page token (conditional write — a concurrent poll can't rewind it).
3. **Flag + notify**: if relevant changes exist, write **one `pending#<source_doc_id>` row per file** — the key is deterministic by *doc identity* (a `detected_at`-prefixed key would mint a new row per re-notification); `detected_at` is an attribute. Row put + `pending_cursor` summary bump (`{pending_count, oldest_detected}` — what `kb_stale` reads in O(1)) are **one TransactWriteItems**, so rows and cursor can never disagree across a crash; a single unbounded "pending set" item would crawl toward DynamoDB's 400 KB limit during a long gap between syncs. Log a `SYNC_DETECTED` event and send a Chat message: `"⚡ 3 new files detected — run kb sync to ingest"`. Sync consumes the `pending#` rows (transactional conditional-delete + cursor decrement per completed doc — a crashed sync resumes with exactly the unprocessed remainder) and recomputes the cursor from the surviving rows at the end of each run.
4. **Channel renewal**: Drive channels expire (max ~7 days, often less). A scheduled task on App Runner re-registers the channel before expiry using the stored `resource_id`. If a renewal is ever missed, the fallback covers the gap.
5. **Polling fallback**: every 6 hours App Runner calls `changes.list` regardless of notifications. Push makes detection fast; polling makes it reliable. A missed webhook can delay detection, never lose a file — the page token guarantees no change is skipped.
6. **Clear**: `kb sync` ingests the pending files and clears the flag on success.

### Operational State & Concurrency

The original sketch kept everything as JSON files in Drive. That breaks once multiple writers exist: Mac `kb sync`, the App Runner webhook handler, MCP tool calls (add_action, resolve), and interactive conflict review can all touch the same state concurrently — JSON-file read-modify-write over Drive has no locking, so lost updates are guaranteed eventually.

**The rule: Drive holds knowledge artifacts; DynamoDB holds operational state.**

| State | Store | Writers | Concurrency control |
|---|---|---|---|
| Wiki pages, summaries, raw docs | Drive | The sync runner (Mac, launchd, or EC2 — whichever holds the sync lock) | **Global sync lock** (below) — exactly one sync runs at a time |
| Email drafts | Drive `_actions/drafts/` | Mac + MCP server | Unique timestamped filenames — append-only, no contention |
| **Canonical fact state** | **DynamoDB** `twashta-facts` | Mac (sync, resolve) + MCP server (resolve) | Transactional supersede/revert (TransactWriteItems) |
| Pending actions (cadence) | **DynamoDB** `twashta-actions` | Mac + MCP server | Conditional writes on item version attribute |
| Conflicts queue | **DynamoDB** `twashta-conflicts` | Mac (detect) + MCP/CLI (resolve) | Conditional write: resolve only succeeds if still `unresolved` |
| Knowledge event log | **DynamoDB** `twashta-events` | Mac + MCP server | Pure appends with unique sort keys — no contention possible |
| Action-source provenance ledger | **DynamoDB** `twashta-action-sources` | Mac + MCP server | Conditional link/remove transitions (mutable state — deliberately *not* in the append-only events table) |
| Attention/read state (what you've seen) | **DynamoDB** `twashta-attention` | Mac + MCP server | Conditional writes on cursor version |
| Pending-sync flag, watch channel state | **DynamoDB** `twashta-sync` | App Runner + Mac | Conditional writes |
| Processed-docs manifest | Drive (written only by the lock-holding sync) | Sync runner | Global sync lock |

**Global sync lock**: "single writer" is only safe while the Mac is the sole runner — the moment launchd or EC2 automation is enabled, two syncs can overlap. So `kb sync` always begins by acquiring a lock item in `twashta-sync` (`item_type: sync_lock`, conditional write on `lock_holder = none OR lease_expired`), records its `sync_run_id`, and heartbeats a 60s lease (refreshed every 30s = LEASE/2). The lock covers the entire critical section: manifest read/write, wiki page writes, Pinecone upserts, and mirror export. A second runner finding a live lock exits with "sync already running on <host>". A crashed runner's lease expires and the next sync proceeds — partially processed docs are safe to re-run because every step is idempotent (fingerprints, conditional writes).

**Lease loss is enforced two ways, checked by `abort_check()` before every write in the critical section.** (1) A heartbeat-failure flag: if a heartbeat's conditional write fails (another runner took the lock), the flag is set and the next `abort_check()` aborts. (2) A **local lease deadline** (wall clock, matching the Dynamo lease, refreshed only on a *successful* heartbeat): `abort_check()` also aborts when the wall clock is past the deadline. The deadline is what covers the case the flag alone misses — the **whole process suspended** past the lease (laptop sleep, SIGSTOP, VM pause), where the heartbeat thread froze too and recorded no failure: on resume the wall clock is already past the deadline, so the stale runner aborts before writing, even though another runner may have acquired the expired lease while it was frozen. (Chunk files are additionally revision-addressed, so even a single stale write couldn't overwrite a newer runner's chunks.)

DynamoDB on-demand pricing at this volume is effectively free (<$1/mo). The App Runner IAM role gains read/write on these seven tables only.

**Human readability is preserved**: every `kb sync` exports current snapshots of actions, conflicts, and recent events to `_manifest/*.json` in Drive — readable, diffable, versioned by Drive, but explicitly **read-only mirrors**. (`twashta-action-sources` is deliberately *not* mirrored — it is internal bookkeeping; its human-readable view is each action's `sources` cache inside the actions mirror.) The DynamoDB copy is authoritative; references to `pending_actions.json` / `conflicts.json` / `knowledge_events.jsonl` / `drive_watch` state elsewhere in this document refer to these exported mirrors.

### DynamoDB Key Design

| Table | PK | SK | GSIs | Notes |
|---|---|---|---|---|
| `twashta-facts` | `project#entity` | Version items: `V#property#scope#version_key` where **`version_key` is deterministic, not random**: `sha256(source_doc_id + source_revision_id + fact_id + scope + evidence_hash)[:16]` — a crashed extraction re-run regenerates the *same* SK, so the conditional re-put no-ops instead of duplicating the version (a ULID here would mint a fresh key per retry). **Idempotency must not block correction**: when the conditional put fails (key exists), the writer compares the stored `value`/`status` and `extraction_schema_version` attributes against the new extraction — identical → true no-op; **different → "re-extraction divergence", routed to review** — the new candidate is parked `needs_review` under a **deterministic** divergence key, `#rx#sha256(value + status + extraction_schema_version)[:12]` (a sequential `#rx<n>` would mint duplicate review items when a timed-out caller retries; identical divergences must converge on one key and no-op). An intentional prompt/schema upgrade bumps `extraction_schema_version` in config and sweeps re-extraction through the same divergence path. Temporal ordering comes from `valid_from`/`extracted_at` attributes, not the SK. · Pointer items: `CURRENT#property#scope` | **GSI-source**: PK `project#source_doc_id` (the *stable* document identity — not the content fingerprint, which changes on every edit), SK `source_revision_id#<item key>` → `kb forget --source drive://...` queries the whole partition (all revisions), while the SOURCE_REPLACED sweep range-queries one revision with `begins_with(<old_revision_id>#)` — no filters, no scans. Fact provenance stores all three fields: `source_doc_id` (stable), `source_revision_id`, `source_fingerprint` (content hash at extraction time). **GSI-review** (sparse): PK `project#review_state`, SK `detected_at` — the `review_state` attribute exists only on items awaiting human attention (`needs_review` versions, `vacated` pointers) → the digest's "Needs Review" section is one range query, and resolving an item deletes the attribute, removing it from the index. ("All current facts for entity X" needs no GSI: Query PK + SK `begins_with CURRENT#`) | **Uniqueness is enforced by the table's primary key, not a GSI** (GSIs cannot enforce uniqueness — two concurrent writers could otherwise both mark items current). Exactly one pointer item can exist per `property#scope`; it holds `current_version` (the live version's SK) plus denormalized value/status for one-read lookups. Every lifecycle transition is a transaction **conditioned on the pointer**: `ConditionExpression: current_version = :expected` — a racing transaction fails cleanly and retries. See fact lifecycle below |
| `twashta-actions` | `project` | **Three item classes** — canonical action rows: `act#<semantic_key>#<instance_key>` (materialized) or ULID (prompt-created) · entity marker rows: `ent#<slug>#<action_event_date>#<action_id>` · **identity marker rows: `aid#<semantic_key>#<action_id>`** (written transactionally for *every* action, both key styles — the dedup lookup path; without it, ULID-keyed prompt actions are invisible to `begins_with` identity reads). For materialized actions: semantic_key from normalized obligation identity, instance_key from the first source's event date. Instance decision on `begins_with` range read: provenance-present → no-op; open instance + same/absent due window → append provenance; open instance + **different period/due window → review** (never auto-absorb a new assignment into last week's open item); only-closed → new instance. Provenance ledger = `twashta-action-sources` items with the `sources_count` invariant (`ACTION_SOURCE_*` events are narrative audit entries only); on-item list is a latest-20 cache. Cascades reach actions via `materialized_action_id` reverse links — no scan. Identity persisted in `action_identity` for **all** actions (ULID-keyed prompt-created ones included, for dedup) | **GSI-due**: keyed on `due_pk` (= `project#status`) / `due_sort` — attributes present **only on canonical action rows, never on `ent#` markers** (sparse index = markers invisible to it). `due_sort` = `due_date` for `followup_pending`/`draft_ready`/`open`/`waiting`, `created_at` for `awaiting_send`, `snoozed_until` for `snoozed`, `flagged_at` for `review`. Every digest and review query is one range read per status partition. **Entity involvement = marker items, not a GSI** (a GSI key holds one value per item, and actions can involve zero, one, or *many* parties — multi-party meetings, org-level actions, self-only tasks): each action write transactionally maintains `ent#<slug>#<action_event_date>#<action_id>` marker items in the same partition, one per involved entity (owner-if-not-self, counterparty, recipient org, any additional participants). **`action_event_date` is an explicit, immutable field meaning "when the obligation arose" — deliberately NOT `created_at`** (row-creation time): for materialized actions it is the source's `document_event_date` (the same value as `instance_key`), so a March transcript backfilled in June indexes its obligation under *March* and a March investigation window finds it; for prompt-created actions it defaults to creation time (the obligation arose when you stated it). A date-window query is a bounded SK range (`ent#sarah_chen#2026-01` … `ent#sarah_chen#2026-06`), never "read every Sarah action ever, then filter"; and because the key never changes, status transitions are a one-attribute update on the marker (`entity_status`, mirrored in the same transaction), never a delete+reinsert. **Index attributes are deliberately disjoint so markers can never pollute GSI-due**: canonical action rows alone carry `due_pk`/`due_sort` (the attributes GSI-due is sparse on); markers carry only `entity_status` for post-range filtering — a marker is structurally incapable of appearing as a duplicate due item. Multi-party actions appear under every party (same two-item-class pattern as `twashta-facts`' V#/CURRENT# items). Self-owned status queries stay on GSI-due | `version` attribute for optimistic locking: every update is `ConditionExpression: version = :expected`; writers retry on `ConditionalCheckFailed` |
| `twashta-conflicts` | `project` | `conflict_id` (ULID) | **GSI-status**: PK `project#status`, SK `detected_at` → "unresolved, oldest first" | Resolve is conditional on `status = unresolved` — double-resolve from CLI and MCP simultaneously is impossible; `fact_id` attribute links to the colliding facts |
| `twashta-events` | `project#entity` (wiki entities) or `project#action#<id>` (action timelines) | `ts#event_ulid` | **GSI-time**: PK `project`, SK `ts` → "what changed in the last 7 days" across all entities; **GSI-conflict**: PK `conflict_id`, SK `ts` → full story of one conflict | **Pure append-only — no mutable items** (provenance link state lives in `twashta-action-sources`); ULID suffix makes same-millisecond events collision-free; no updates, no deletes (except `--redact-events` content rewrite) |
| `twashta-action-sources` | `project#action_id` | `source_ref` — a fact version (`<source_fact_version>`) for materialized provenance, or a **synthetic prompt key `prompt#<session_or_request_ulid>`** for prompt origins (add_action / kb agent), which have no fact version. Both follow the same conditional link/remove semantics and count toward `sources_count` | **GSI-project**: PK `project`, SK `action_id#source_ref` → project-level enumeration for teardown/audit without knowing action ids ("all links for one action" needs no GSI — one partition query) | **Mutable provenance ledger** — deliberately separate from the append-only events table: `{state: linked\|removed, linked_at, removed_at, removal_reason}`. Conditional transitions (link iff absent, remove iff linked) make retries no-op; `sources_count` on the action adjusts in the same transaction. Revision refresh = conditional REMOVE old + LINK new in one transaction, count net-unchanged |
| `twashta-attention` | `project#surface` (`surface` = `brief` \| `missed` \| `review` \| `followups`; keyed `#<user>` -ready for future multi-user) | `cursor` (single item per surface) plus `ack#<item_id>` items | — ("all acks for a surface" = one partition query) | **Durable attention/read state** — what `kb today` and `kb missed` mean by "since you last looked": `cursor` holds `last_seen_event_ts` + `last_brief_at` (conditional update on version); `ack#` items mark individual brief items acknowledged, dismissed, or already-shown (so a dismissed FYI doesn't reappear daily, and "what changed" is a genuine delta against the cursor, not a guess). TTL on `ack#` items (90d) keeps the partition bounded |
| `twashta-sync` | `project` | `item_type` (`watch_channel` \| `pending#<source_doc_id>` (deterministic doc key; `detected_at` attribute; row+cursor mutations are TransactWriteItems) + `pending_cursor` \| `last_sync` \| `sync_lock` \| `recompile_queue` \| `replay_run#<id>` \| `replacement_run#<id>` \| `forget_run#<id>` \| `signal#<signal_id>` — deterministic id, conditional put, `detected_at` + lifecycle `state`; full schema `{signal_type, source_doc_id, source_revision_id, thread_id?, entities[], counterparty?, action_candidate_hash, detector_version, state, covered_by?}`; `expires_at_epoch` stamped **only on lifecycle exit** (90d for resolved and dismissed — **never on active rows**: do not add TTL to active signals); **DynamoDB TTL enabled on this table** for transient classes) | — | Page-token advance and pending-set updates are conditional writes. `sync_lock` is the global lock (conditional acquire on `lock_holder = none OR lease_expired`, 60s heartbeat lease). `recompile_queue` holds entity pages awaiting recompile after MCP-side conflict resolutions |

Idempotency keys: ingestion writes carry the doc `fingerprint` as a natural idempotency key, and **fact version writes are deterministic by construction** (`version_key` above) — replaying a partially failed `kb sync` or replacement cascade re-issues identical keys and the already-applied writes no-op. ULIDs are used only where collision-free *ordering* matters and retries create genuinely new items (actions, conflicts, events); they are generated client-side (sortable, no coordination needed).

### Fact Lifecycle in `twashta-facts`

Every version of every fact is a `V#`-prefixed item; one `CURRENT#property#scope` pointer item per fact marks the live version. **The wiki is a human-readable projection of this table — `twashta-facts` is the truth.**

```
state: current      → the live version; the CURRENT# pointer item references it.
state: superseded   → closed version: valid_to set, pointer moved on, supersedes chain intact.
state: needs_review → parked (low-confidence/low-authority DECIDED). No pointer — invisible
                      to canonical reads until promoted via `kb review resolve`
                      (CLI) or `resolve_review_item` (MCP).
state: held         → the incoming side of an open conflict; conflict_id links to twashta-conflicts.
state: discarded    → keep_old resolution outcome; retained for audit, never queried.
state: revision_replaced → from a superseded source revision (SOURCE_REPLACED cascade);
                      audit-only, excluded from canonical reads and replay evidence.
```

The pointer item itself carries a `pointer_state`: **`live`** (references the current version) or **`vacated`** (the fact existed but currently has no trusted value — e.g. its current version was forgotten, or it's pending a Needs Review decision; carries `vacated_reason` and a tombstone reference). A pointer is **never deleted** once created — "no current fact" is an explicit, queryable state, not an ambiguous absence that could mean "never existed" or "race lost the pointer". Canonical reads treat `vacated` as "the KB knows this fact is unresolved" and say so.

Atomic transitions are `TransactWriteItems` that always include the `CURRENT#property#scope` pointer item with a condition on its `current_version` (or `pointer_state`) — the primary key guarantees at most one pointer exists, and the condition guarantees no lost update; canonical state can never have two live versions, and "zero current" only ever exists as an explicit `vacated` pointer:

- **Supersede** (explicit succession or `accept_new`): one transaction — old version: `state=superseded`, set `valid_to`; new version: `state=current`, `supersedes=<old SK>`; pointer: `current_version=<new SK>` **iff** `current_version=<old SK>`.
- **Revert** (`kb fact revert --entity <e> --property <p> [--scope <s>] [--to-version <ulid>]`, defaulting to the immediately prior version; MCP equivalent `revert_fact`): supersessions are not conflicts and have no conflict_id, so revert is addressed by fact identity + version chain. The mirror transaction moves the pointer back; both moves logged as events.
- **Promote** (`needs_review → current`, or `held → current` via `accept_new`): transaction creates or updates the pointer (conditioned on its absence or expected version) and closes the displaced version if any.
- **Discard** (`keep_old`): single conditional write on the held version — the pointer is untouched.
- **Split** (`both_valid`): one transaction — original-scope pointer set `vacated_reason: split`, two new version items and two live pointers created under the resolver-defined refined scopes, `FACT_SPLIT` logged with the context note.

This is what makes "retrieval reflects resolution immediately" true even when the wiki page recompile is queued: canonical reads (`get_entity`, fact lookups, draft-agent context) query the `CURRENT#` pointer items on `twashta-facts`, not the wiki markdown.

---

## 11. Notifications: Google Chat Webhook  

All system alerts are sent to a dedicated **Twashta** Google Chat space via webhook.

**To set up**: Create a Google Chat space → Manage Webhooks → copy URL → set as `GOOGLE_CHAT_WEBHOOK_URL` env variable.

### Notification Types

| Event | Message format |
|---|---|
| Daily digest ready | `📋 Daily digest — 3 actions due today, 2 drafts ready. [link]` |
| Draft staged | `✉️ Draft ready: reply to Sarah Chen — CC6.1 access review. Review at twashta-kb/_actions/drafts/...` |
| Conflict detected | `⚠️ KB Conflict: "[new claim]" (June 11) contradicts DECIDED fact "[old claim]" (April 3). Resolve: kb conflicts --review` |
| Sync complete | `🔄 Sync complete — 4 new docs, 12 entity pages updated, 0 conflicts` |
| Ingestion error | `🚨 Ingestion error: [error message]. Run log: twashta-kb/logs/...` |

---

## 12. Claude Code MCP Server

The KB MCP server is hosted on AWS App Runner as an HTTP/SSE endpoint — reachable from any Claude surface, not just your Mac. This means the same knowledge base is available whether you are in Claude Code on your laptop, Claude Code in a browser, or the claude.ai web interface.

**Interaction surfaces:**

| Surface | Access method | Use case |
|---|---|---|
| Claude Code (Mac desktop/CLI) | MCP via `~/.claude/settings.json` | Daily engineering work with KB context |
| Claude.ai web (browser) | MCP server URL added in Claude settings | Access from any machine, any location |
| `kb` CLI | Direct Python — no MCP needed | Batch sync, conflict review, scripting |
| Google Chat | Passive — notifications pushed to you | Alerts, digests, conflict flags |

Because the MCP server is a remote HTTP endpoint (not local), adding it once in claude.ai settings makes the KB available in every web session automatically.

### MCP Tools Exposed

All tools take one canonical scoping parameter: **`project`** (defaulting to the CLAUDE.md-mapped project). Pinecone namespaces are an internal implementation detail derived from the project — they never appear in any tool interface.

| Tool | Description |
|---|---|
| `search_kb` | Tiered retrieval: canonical facts from `twashta-facts` for recognized entities (Tier 0) first, then hybrid vector search over wiki projection + summaries + labeled raw evidence, then entity-expansion second pass. Response flags: `replay_in_progress` per mid-replay entity, and **`kb_stale: {pending_files, oldest_detected}`** whenever unprocessed changes exist. `sensitive: true` facts excluded unless `include_sensitive`. Args: `{query, project?, top_k?, include_sensitive?}` |
| `get_entity` | Canonical current facts from `twashta-facts` + the wiki projection page. Response flags: `recompile_pending: true` when the page lags a recent resolution (facts are authoritative), `replay_in_progress: true` when the entity is mid-replay (each fact returned is individually valid, but the set may still shift — agents are instructed to caveat conclusions that hinge on this entity), and **`kb_stale: {pending_files, oldest_detected}`** whenever unprocessed changes exist. `sensitive: true` facts redacted unless `include_sensitive`. Args: `{entity_type, entity_name, project?, include_sensitive?}` |
| `list_pending_actions` | The **open action queue** — `awaiting_send` (drafts you haven't sent), `followup_pending` (clocks running), `draft_ready` (follow-ups staged), `open` (tasks/reminders), `waiting` (whom to poke), `snoozed` — so "what do I need to send/do/chase?" is one call; completed/cancelled excluded. **Bounded like every MCP read**: `limit` (default 25 per status partition, due-soonest first) + `cursor` pagination; the response notes truncation. The CLI pages through everything. Args: `{types?, statuses?, days_ahead?, limit?, cursor?, project?}` |
| `add_action` | Add an item to the cadence tracker. Args: `{type: email_follow_up\|task\|reminder\|waiting_on_other, subject, context, recipient?, owner?, cadence_days_after_send?, due_date?, related_draft?, priority?, project?}`. Validated by type: `email_follow_up` requires `recipient` + `cadence_days_after_send` (+ usually `related_draft`), starts `awaiting_send` with `due_date: null` (supplying one is rejected — computed at `kb mark-sent`); `task`/`reminder` start `open`, `waiting_on_other` requires `owner` (entity slug) and starts `waiting`; for all three, `due_date` is optional — when absent, `default_action_horizon_days` applies with `due_date_source: default_horizon`, exactly as for materialized ACTION facts ("track that Sarah owes me the evidence" must not be rejected for lacking a date). The tool computes and persists `action_identity` from its inputs so prompt-created actions participate in dedup. **Side effect**: runs signal reconciliation — matching `active` `signal#` rows become `resolved` with `covered_by` (a "thread needs a response" signal dies the moment this action covers it) |
| `stage_draft` | Persist a draft to `_actions/drafts/`. **The calling Claude (Code or claude.ai) composes the draft body client-side from retrieved context; the MCP server only stores it** — consistent with the server running no inference. Stamps `kb_stale_warning` into the YAML when the KB is stale; **refuses high-stakes drafts** (external recipient / client project) past `block_stale_drafts_hours` unless `allow_stale: true` (logged). Args: `{to, subject, body, context, project?, allow_stale?}` |
| `get_conflicts` | Retrieve unresolved knowledge conflicts. Args: `{project?}` |
| `resolve_conflict` | Resolve a conflict from any Claude surface. Args: `{conflict_id, action: accept_new\|keep_old\|both_valid\|defer, note?, split_scopes?}`. For `both_valid`, `split_scopes` is **required and structured** — `[{fact_side: "existing"\|"incoming", scope: "<refined scope>"}, ...]` — a free-text note is not a safe schema for a transaction that creates two pointers. One transaction: updates **`twashta-facts`** (the canonical Tier 0 state — the most important side effect) + `twashta-conflicts` (conditional on `unresolved`) + event log, then queues the entity-page recompile for next `kb sync`; runs signal reconciliation (matching `active` signals → `resolved`/`covered_by`) |
| `list_review_items` | Everything awaiting human attention that is **not** a conflict: `needs_review` facts, `vacated` pointers (e.g. post-forget), provisional vocabulary properties (all via GSI-review on `twashta-facts`), plus cascade-flagged actions (`status: review` — one GSI-due range read on `project#review`). Args: `{kind?, project?}` |
| `resolve_review_item` | Resolve a review item: promote a `needs_review` fact to current, restore-prior or permanently vacate a `vacated` pointer, confirm or merge a provisional vocab property, keep-or-cancel a cascade-flagged action. Same transactional semantics as conflict resolution; runs signal reconciliation (matching `active` signals → `resolved`/`covered_by`). Args: `{item_id, action, note?, project?}` |
| `ingest_snippet` | **Capture-only**: writes the raw snippet to Drive `_raw/snippets/` and sets the pending-sync flag. Full processing (summarize → normalize → conflict-check → embed) happens at the next `kb sync` — the MCP server never runs LLM inference. Args: `{text, type?, project?}` |
| `revert_fact` | Undo a supersession by fact identity (no conflict_id — supersessions aren't conflicts). **Runs signal reconciliation in reverse**: signals whose basis or `covered_by` referenced the reverted state are re-evaluated — decision-drift, assumption-invalidated, and ownership signals especially — reactivating (`SIGNAL_REOPENED`) or staying resolved with an audit reason. Args: `{entity, property, scope?, to_version?, project?}` |
| `kb_history` | Audit trail from the event log. Args: `{entity? \| conflict_id? \| days?, project?}` |

### Executive Tools

**The executive tools honor the no-inference rule via a strict division of labor**: the server computes everything *deterministic* — priority scores (arithmetic), bucket assignment (rules), action-queue joins, fact/evidence assembly, already-computed sync outputs — and returns a **structured context packet**. The *calling Claude* (Code or claude.ai, or the local CLI's `claude` subprocess) composes the narrative: why-it-matters sentences, talking points, draft bodies — then persists drafts via `stage_draft`. No Anthropic API calls ever happen on App Runner.

**Reads never advance attention state.** An MCP tool call can succeed while the response is lost, interrupted, or consumed as intermediate agent context the user never sees — so "the brief was fetched" must not mean "the brief was seen." `daily_brief` and `missed_signals` return a **`view_token`** (the brief run id); the cursor commits only when `mark_viewed` is called with that token after the user actually got the rendering (the CLI does this automatically post-render; agents are instructed likewise).

| Tool | Description |
|---|---|
| `daily_brief` | Structured brief packet: scored + bucketed items (Urgent/Important/Waiting/Risky/FYI), each with evidence refs and machine-proposed next-action commands, plus a `view_token`. Calling Claude renders the narrative brief from it. `sensitive: true` fields redacted unless `include_sensitive`. Args: `{project?, include_sensitive?}` |
| `missed_signals` | The Missed-Signal Detector's *already-computed*, **`active`-state** signals (LLM analysis happened in `kb sync`; never recomputed on read; resolved/dismissed signals excluded — a signal covered by a later action or resolution does not reappear) plus **doc metadata only** for new/changed docs in the window — titles, types, dates, entities, `text_ref`s; **never hydrated raw text** (full text flows only through `search_kb`'s hydration path, with its Tier-3 evidence labeling and `include_sensitive` gating). **Bounded by default**: `limit` (default 50, newest first) + `cursor` pagination, and the packet is capped at a response token budget — a six-month `--since` backfill pages, it does not blow the context window this design exists to avoid. Returns `view_token`. Args: `{since?, limit?, cursor?, project?, include_sensitive?}` |
| `meeting_brief` | Meeting-prep context packet: stakeholder cards, open items both directions, prior decisions, relevant history — calling Claude composes the talking points. Cards redact `sensitive: true` fields unless `include_sensitive` (sensitive topics on stakeholder cards are exactly what this gate exists for). Args: `{meeting_context, project?, include_sensitive?}` |
| `triage_issue` | Issue triage context packet per the Output Contract: history timeline, canonical facts, people, decisions, obligations, documents to inspect, and explicit confidence gaps — calling Claude writes the suggested questions and the draft (staged via `stage_draft`). Args: `{issue, project?, include_sensitive?}` |
| `investigate` | Investigation context packet per the investigation output contract: evidence map (strict labels), typed timeline skeleton, version chains, provenance joins, dependency graph, candidate contradictions — assembled deterministically at the `investigation` budget via the fixed search plan (Section 2), with `evidence_truncated` + continuation cursor when the budget clips; calling Claude writes hypotheses, drift analysis, and next moves. Args: `{issue, cursor?, project?, include_sensitive?}` |
| `trace` | Pure-data lineage, no LLM anywhere: a fact's version chain + provenance, an action's sources + state history + drafts, or a doc's full output tree (facts, actions, conflicts). Fact *values* in chains are subject to the same `sensitive: true` redaction as everywhere else. Args: `{fact_id? \| action_id? \| source_doc_id?, project?, include_sensitive?}` |
| `mark_viewed` | Commit the attention cursor for a rendered brief — the only way reads become "seen". Args: `{view_token, project?}` |
| `ack_brief_item` | Mark an individual brief item acknowledged or dismissed — writes `twashta-attention` ack state; **when the item is a signal, dismissal is one transaction that also sets the `signal#` row `state: dismissed`** (one invariant, two stores updated together — `missed_signals`' active-only filter needs no ack-join). Args: `{item_id, dismiss?, project?}` |

### CLAUDE.md Pointer (Claude Code projects)

Add to `.claude/CLAUDE.md` in each project. When using claude.ai web, the same instructions can be pasted into a Project's custom instructions field:

```markdown
# Twashta Knowledge Base

Connected to the Twashta Knowledge Base via MCP (twashta server).

Available tools:
- `search_kb`: search meetings, emails, decisions by natural language query
- `get_entity`: get current state of a person, topic, or org
- `list_pending_actions`: the full open email/action queue — unsent drafts, running follow-up clocks, staged follow-ups, snoozed items
- `add_action`: schedule a follow-up reminder
- `stage_draft`: save an email draft for review (never auto-sends)
- `get_conflicts`: list unresolved knowledge conflicts
- `resolve_conflict`: resolve a conflict (accept_new / keep_old / both_valid / defer)
- `list_review_items` / `resolve_review_item`: handle non-conflict review queue (needs_review facts, vacated pointers, provisional vocab)
- `revert_fact`: undo an auto-supersession by fact identity
- `ingest_snippet`: add a pasted Teams/Outlook message to the KB
- `kb_history`: audit trail for a specific entity or conflict

When answering questions about workspace history, decisions, or people:
ALWAYS call search_kb first. KB context is more accurate than training data.
For any email draft request: always call stage_draft, never compose inline only.
```

**For claude.ai web**: add the MCP server URL in Settings → Integrations → Add MCP Server. The same CLAUDE.md instructions go in Settings → Projects → Custom Instructions for the relevant project. No CLI needed for daily use.

### MCP Server Architecture

Hosted on **AWS App Runner** using your existing AWS account (`~/.aws/`). App Runner runs a container from ECR, exposes a public HTTPS URL, and supports the long-lived SSE connections the MCP protocol needs. Note: App Runner does **not** scale to zero — idle services keep provisioned container memory and bill for it (a 0.25 vCPU / 0.5 GB instance idles at roughly $5/mo). That always-warm instance is what makes SSE connections reliable; if cost ever matters more than latency, the service can be paused manually (`aws apprunner pause-service`) or the server can be ported to Lambda + API Gateway using the streamable-HTTP MCP transport.

```dockerfile
# Dockerfile for MCP server
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install fastapi uvicorn voyageai pinecone google-auth google-api-python-client
COPY kb/mcp_server.py .
CMD ["uvicorn", "mcp_server:app", "--host", "0.0.0.0", "--port", "8080"]
```

Deploy:
```bash
# Build and push to ECR, then deploy via App Runner
aws ecr create-repository --repository-name twashta-mcp
docker build -t twashta-mcp .
docker tag twashta-mcp:latest <account>.dkr.ecr.<region>.amazonaws.com/twashta-mcp:latest
docker push <account>.dkr.ecr.<region>.amazonaws.com/twashta-mcp:latest

# App Runner picks up the image and exposes: https://<id>.<region>.awsapprunner.com
```

Secrets (Pinecone key, Voyage AI key, Drive service account) stored in **AWS Secrets Manager** — App Runner injects them as env vars at runtime. No secrets in the image.

The MCP server URL is added to `.claude/settings.json` globally, with the bearer token passed as a header (Claude Code supports per-server headers; claude.ai web custom connectors likewise send an Authorization header configured at setup):
```json
{
  "mcpServers": {
    "twashta": {
      "url": "https://<id>.<region>.awsapprunner.com/mcp",
      "type": "sse",
      "headers": {
        "Authorization": "Bearer ${TWASHTA_MCP_TOKEN}"
      }
    }
  }
}
```
If a client surface ever cannot send custom headers, the fallback is a signed token as a URL path segment (`/mcp/<token>`) — functional but weaker (URLs leak into logs), so headers are the default and the URL-token route is opt-in per client.

---

## 13. Multi-Project Architecture

### Project Hierarchy

The system supports a two-level project tree. Sub-projects inherit parent context automatically — RAG searches pull from both the sub-project KB and the parent KB, with sub-project results ranked higher. Parent projects do not inherit sub-project knowledge (one-way inheritance).

```
workspace
├── work/              ← parent project (internal ops, compliance, hiring)
│   ├── client-a/             ← sub-project: full own KB + inherits work
│   ├── vendor-mgmt/           ← sub-project: vendor comms + inherits work
│   └── hiring-q3/             ← sub-project: Q3 hiring + inherits work
└── personal/                  ← separate parent project (no shared context)
```

**Context inheritance in RAG searches:**
When you run a query in the `client-a` project:
1. Searches `client-a` Pinecone namespace first (full weight)
2. Falls back to `work` namespace (lower weight, clearly labeled in output)
3. Results distinguish which project each chunk came from

**Draft context:** Email drafts generated in `client-a` can reference both client-specific entities and parent-project people/decisions. The draft clearly notes which sources came from the parent context.

### Project Registry

**`twashta.yaml` is the single authoritative registry** — but it is **private**: gitignored (only `twashta.example.yaml` is committed, see Section 18) because project names, client names, and folder IDs are workspace metadata. It is versioned and shared across your machines via its sync to `twashta-kb/_manifest/twashta.yaml` in Drive. `kb new-project` edits `twashta.yaml`; the MCP server and every CLI command read project definitions from it. There is no second registry.

The only local state is `~/.twashta/state.json` — a tiny per-machine file holding what cannot live in a shared config: the **active project pointer** for this machine and cached resolved values (e.g., folder names → Drive folder IDs looked up at first use):

```json
{
  "active_project": "client-a",
  "cache": {
    "drive_folder_ids": { "Meetings": "1Bxi...", "Client A Docs": "2Cxj..." }
  }
}
```

Deleting `state.json` loses nothing — the active pointer resets to the default project and the cache repopulates from the Drive API. `twashta.yaml` remains the truth.

### Creating and Switching Projects

**Create a new top-level project:**
```bash
kb new-project work \
  --display "Work" \
  --drive-folder "Meetings"     # name of the Drive folder to watch

# Output:
# ✅ Project created: work
# Drive folder: Meetings (ID: 1Bxi...)
# Pinecone namespace: work
# Run 'kb use work' to make it active
# Run 'kb ingest' to start ingestion
```

**Create a sub-project:**
```bash
kb new-project client-a \
  --display "Client A Engagement" \
  --parent work \
  --drive-folder "Client A Docs"

# Output:
# ✅ Sub-project created: client-a (parent: work)
# Inherits context from: work
# Drive folder: Client A Docs (ID: 2Cxj...)
```

**List all projects:**
```bash
kb projects

# Output:
# Active project: client-a
#
# PROJECT              TYPE        PARENT          STATUS    LAST INGESTED
# work         parent      —               active    2026-06-11 08:02
#   client-a          sub         work    active    2026-06-11 08:05
#   vendor-mgmt        sub         work    active    2026-06-10 08:03
# personal             parent      —               active    2026-06-09 09:00
```

**Switch active project:**
```bash
kb use client-a

# Output:
# ✅ Active project: client-a (sub-project of work)
# All kb commands now operate on client-a + work context

kb use work
# ✅ Active project: work
```

**Check current status:**
```bash
kb status

# Output:
# Active project: client-a
# Parent: work
# Drive folder: Client A Docs (ID: 2Cxj...)
# Docs ingested: 47 (client-a) + 312 (work, inherited)
# Pinecone vectors: 4,800 (client-a) + 28,000 (work)
# Pending actions: 3 (client-a) + 2 (work)
# Unresolved conflicts: 1 (client-a) + 2 (work)
```

### Project-Scoped CLI

Every `kb` command respects the active project by default. You can always override:
```bash
kb ingest                          # ingest for active project
kb ingest --project client-a      # ingest for a specific project
kb ask "what did we decide about X"              # searches active project (+ parent)
kb ask "what did we decide about X" --project work  # explicit project
kb draft "reply to client" --project client-a
kb conflicts --project client-a
```

### MCP Server + Claude Code Project Context

The MCP server accepts an optional `project` parameter on every tool. Each code repo's `CLAUDE.md` specifies which KB project it belongs to:

```markdown
<!-- In a client project's CLAUDE.md -->
# Twashta Knowledge Base — Client A
This project is mapped to KB project: **client-a**
KB searches automatically include the parent project's context.
```

The MCP server resolves context inheritance transparently — Claude Code doesn't need to know about the hierarchy; it just calls `search_kb` and gets the right results.

---

## 14. Conflict Resolution Workflow

### What a conflict looks like

**Google Chat notification (fires immediately when a sync detects a conflict):**
```
⚠️ KB Conflict — work

New claim (June 11, 2026-06-11-auditor-call.md):
  "Access reviews are conducted monthly" [DECIDED]

Contradicts (April 3, hr-security-policy-v2.pdf):
  "Access reviews are conducted quarterly" [DECIDED]

ID: conflict_003 | Entity: wiki/topics/soc2_compliance.md
Resolve: kb resolve conflict_003
```

### Show All Conflicts (Table View)

```bash
kb conflicts
# or scoped to a project:
kb conflicts --project work

# Output:
# 3 unresolved conflicts — project: work
#
# ID           DATE    ENTITY                     SUMMARY
# conflict_001  Jun 9  wiki/topics/soc2            "quarterly" vs "monthly" access reviews
# conflict_002  Jun 8  wiki/orgs/cloudflare        "DPA v1 current" vs "DPA v2 signed"
# conflict_003  Jun 5  wiki/people/preeti_agarwal  "senior engineer" vs "lead engineer" title
#
# Use 'kb conflicts --review' for interactive one-by-one resolution
# Use 'kb resolve <ID> --action <accept_new|keep_old|both_valid|defer>' for direct resolution
```

### Interactive One-by-One Review

```bash
kb conflicts --review
# or specific project:
kb conflicts --review --project work

# --- Output ---
# 3 unresolved conflicts | project: work | reviewing 1 of 3
# ──────────────────────────────────────────────────────────────────
# Conflict: conflict_001
# Entity:   wiki/topics/soc2_compliance.md
#
# EXISTING fact (April 3 — hr-security-policy-v2.pdf):
#   "Access reviews are conducted quarterly"
#
# NEW claim (June 11 — 2026-06-11-auditor-call.md):
#   "Access reviews are conducted monthly"
#
# [A] accept_new   — update KB: "monthly" is now the fact
# [K] keep_old     — discard "monthly", mark it SPECULATIVE in source
# [B] both_valid   — both coexist (you'll add a context note)
# [D] defer        — skip, remind me tomorrow
# [S] show source  — show surrounding context from both documents
# [Q] quit review
#
# Your choice (A/K/B/D/S/Q): _
```

If you press **B** (both valid), it prompts for the two refined scopes (structured — these become the new pointer keys) plus an optional note:
```
# Scope for the EXISTING fact ("quarterly"):
> standard accounts
# Scope for the NEW fact ("monthly"):
> privileged access accounts
# Optional note:
> auditor call was about privileged accounts specifically
# ✅ FACT_SPLIT: two scoped facts now current. Entity page recompiled.
# 2 conflicts remaining. Continue? (Y/N): _
```

If you press **S** (show source), it prints the 5 lines before and after the conflicting claim in each source document, then returns to the same conflict prompt.

### Direct Resolution (no interactive prompt)

```bash
# Fast resolution by ID:
kb resolve conflict_001 --action accept_new
kb resolve conflict_001 --action keep_old --note "June 11 transcript was discussing a proposal"
kb resolve conflict_001 --action both_valid \
  --existing-scope "standard accounts" --incoming-scope "privileged accounts" \
  --note "auditor call was about privileged accounts specifically"
kb resolve conflict_001 --action defer

# Natural language (via agent):
kb ask "resolve conflict_001 — keep_old, the auditor was discussing a future proposal not a decision"
```

### Resolution Options

| Action | When to use | What happens in the KB |
|---|---|---|
| `accept_new` | Newer doc is correct — policy or reality changed | Old fact moved to History section; new fact updates Current State |
| `keep_old` | New source was speculative, proposed, or incorrectly extracted | New item re-tagged as `SPECULATIVE` in its source summary; entity page unchanged |
| `both_valid` | Both coexist in different contexts (e.g. per role, per environment) | **FACT_SPLIT — a real Tier 0 transaction**, since one `property#scope` can only have one live pointer: the **structured `split_scopes` argument defines the two distinct scopes** (e.g. `"privileged accounts"` / `"standard accounts"` — the free-text note is commentary only, never parsed), and one transaction closes the original-scope pointer (`vacated_reason: split`), creates two version items + two live `CURRENT#property#<new-scope>` pointers, and logs `FACT_SPLIT` with the note. The wiki projection then renders both facts with their scopes |
| `defer` | Not sure yet | Stays in the conflicts queue, re-surfaces in tomorrow's digest |

### After Resolution

The resolution + timestamp + note is written to `twashta-conflicts` (conditional on `status = unresolved`) plus a `CONFLICT_RESOLVED` event. **When the entity page updates depends on where you resolved:**

- **Mac CLI** (`kb resolve`, `kb conflicts --review`): the page recompiles immediately — the `claude` CLI is right there.
- **MCP** (Claude Code / claude.ai `resolve_conflict`): the MCP server has no LLM, so it updates DynamoDB, pushes the entity onto the `recompile_queue` in `twashta-sync`, and the page re-synthesizes at the next `kb sync`. Until then, retrieval already reflects the resolution — the resolve transaction updates `twashta-facts` (the canonical Tier 0 store) in the same operation; only the human-readable wiki projection lags, and it says so in its header (`⟳ recompile pending`).

Confirmation sent to Google Chat — wording reflects which path ran:
```
# Resolved from Mac CLI:
✅ Conflict resolved: conflict_001
   Action: keep_old
   Note: "June 11 transcript discussed a proposal, not a committed policy change"
   Canonical facts updated · page recompiled: wiki/topics/soc2_compliance.md
   2 conflicts remaining

# Resolved from MCP (Claude Code / claude.ai):
✅ Conflict resolved: conflict_001
   Action: keep_old
   Canonical facts updated · page recompile queued for next kb sync
   2 conflicts remaining
```

---

## 15. Security & Data Governance

Client and internal content flows through third-party services (Voyage AI, Pinecone) and an internet-facing MCP endpoint. Namespace separation alone is not a security model. The controls below are part of the design, not an afterthought.

### MCP Server Authentication

The App Runner service exposes **two routes with two auth models** — Drive's push notifications cannot send a bearer token, so pretending one rule covers both would leave the webhook either broken or unauthenticated:

- **`/mcp`** — bearer-token auth, as below. Never public-anonymous.
- **`/drive/webhook`** — authenticated by notification validation, not bearer: the handler accepts a POST only if its `X-Goog-Channel-ID` and `X-Goog-Resource-ID` headers match the channel/resource pair stored in `twashta-sync` at `changes.watch` registration, and the `X-Goog-Channel-Token` equals the random per-channel token we minted at registration (Drive echoes it back). Anything else is a 404 with no side effects. The handler's only write is the pending-set update — a forged notification that somehow passed could at worst trigger a redundant `changes.list` poll, which returns only what Drive actually has.

For `/mcp`, every request requires a bearer token:

- A long random token per client surface (one for Claude Code, one for claude.ai web) stored in AWS Secrets Manager; the server validates on every request and rejects unauthenticated calls with 401.
- Tokens are revocable individually (lost laptop → revoke one token, others unaffected) and rotated quarterly.
- The MCP URL in `.claude/settings.json` carries the token via header config; treat the URL+token pair as a secret.
- App Runner access logs (who called which tool, when, from where) ship to CloudWatch with 90-day retention — this is the access-logging trail for the KB itself.

### Least-Privilege Access Scopes

| Credential | Scope | Why |
|---|---|---|
| Drive service account — sources | `drive.readonly`, shared only with the specific *external* source folders (your existing Meetings folder, client doc folders, etc.) | Ingestion never needs write access to your originals |
| Drive service account — KB folder | Write access to the `twashta-kb/` folder only — **including `twashta-kb/_raw/`**, which is a KB-owned intake area, not an external source | Compiler writes wiki/manifest-mirrors/drafts; MCP `ingest_snippet` writes captured snippets to `_raw/snippets/`. External source folders stay read-only; everything writable lives under the one KB folder |
| Gmail (future) | `gmail.readonly` + `gmail.compose` | Read threads, create drafts — **no send scope, ever** |
| AWS IAM role for App Runner | Secrets Manager read (specific secrets) + CloudWatch write + DynamoDB read/write **scoped to the seven `twashta-*` tables and their GSIs** | No S3, no EC2, no admin, no table-create. Pinecone and Drive access are not IAM — they use the API key / service-account JSON injected from Secrets Manager (Drive writes limited to the `twashta-kb/` folder by the service account's sharing scope) |

### Third-Party Data Handling

- **Voyage AI**: receives document chunks for embedding. Use the API tier with zero data retention (verify current terms at signup); chunks are transient — embeddings come back, text is not stored by the provider.
- **Pinecone**: stores embeddings + metadata. Embeddings are not reversible to full text, but **metadata is** — so metadata carries only IDs, dates, types, and entity names, never raw content snippets. Encryption at rest is on by default in Pinecone serverless; all transport is TLS.
- **Anthropic**: with `claude_cli`, content is covered by your existing subscription terms; with `anthropic_api`, API data is not used for training by default.
- A `PROVIDERS.md` in the repo records which providers see what data, under which terms, reviewed at setup — so any cloner makes these decisions consciously.

### Client Data & PII Policy

- Client engagements (e.g., `client-a`) are flagged `client: true` in `twashta.yaml`. For client projects: parent-context inheritance is **one-way only** (client project may read internal context; internal queries never read client namespaces), and drafts generated in a client project are watermarked with the project name in their YAML front matter.
- PII minimization follows the same rule as the wiki: people are referenced by entity slug (`sarah_chen`) in metadata and logs; emails/phone numbers live only inside the entity page body in Drive, never in Pinecone metadata or event-log lines.
- **Explicit, scoped exceptions** — three operational stores cannot function without recipient addresses, and the design names them rather than pretending otherwise:
  1. `twashta-actions` items (recipient field) — required to draft the follow-up; protected by table-scoped IAM.
  2. Draft front matter in `_actions/drafts/` (to/cc) — required to send; protected by the Drive folder ACL.
  3. Normalized-envelope `participants` metadata — required for entity attribution; lives in the Drive-side envelope only and is converted to slugs before anything reaches Pinecone metadata or the event log.

  Everywhere else stays slug-only: Chat notifications say `→ sarah_chen (QA Auditor Firm)` not the address, event-log lines carry slugs, Drive mirror exports of actions redact the recipient column (`s****@auditfirm.com`) since mirrors are convenience copies that don't need to be actionable.
- **Fact values in `twashta-facts`** follow explicit content rules, since Tier 0 is now the most-read store:
  - People are always entity slugs in fact values, never raw contact details — `account_owner: sarah_chen`, not an email address. Contact details are themselves facts on the person's entity (`email`, `phone` properties) flagged `sensitive: true`.
  - `sensitive: true` facts are excluded from Drive mirror exports and digest/Chat messages (shown as `email: [sensitive — kb get-entity to view]`), returned by MCP tools only with an explicit `include_sensitive: true` argument, and redacted (salted-hash) rather than deleted by `kb forget --redact-events` so the version chain stays auditable.
  - High-sensitivity categories (health, compensation, government IDs) are not stored as fact values at all — the fact records that the information exists and where (`compensation_discussed_in: <doc ref>`), and the value stays in the source document under Drive's access control.

### Deletion & Retention

Right-to-forget must cascade — deleting the source alone is not deletion:

```bash
kb forget --source drive://1Bxi...     # or --entity wiki/people/x.md, or --project client-a
```

The `forget` command cascade — **`twashta-facts` first, because Tier 0 retrieval reads it before anything else**:

**Pre-ingest forget (short-circuit path)**: a captured snippet or session transcript can be forgotten *before* any sync has processed it — at which point GSI-source, the manifest entry, and every downstream artifact don't exist yet, and the cascade below would find nothing while the raw file survived. When the target has no manifest entry: locate the file via its `pending#` row in `twashta-sync` and the `_raw/` listing, delete the KB-owned raw file, delete the `pending#` row + decrement the `pending_cursor` (conditional writes), and write a **tombstone manifest entry** keyed by the file's content hash with state `forgotten` — so a later re-detection (or re-paste of the identical snippet) cannot resurrect it through ingestion. Then stop; nothing else exists to clean.

The full cascade, for docs that have been ingested:

0. **Preflight plan**: before deleting anything, query GSI-source for the doc and snapshot an immutable plan — every fact version (with its `fact_id`/`scope`, needed to recompute linked action ids *after* the facts are gone), affected pointers, linked action ids, open conflict ids, Pinecone chunk ids, the chunk file path, **and the doc's residual `signal#` rows in every lifecycle state** (prefix scan filtered by `source_doc_id` — active rows have no TTL at all, and tombstones last 90 days; source-derived signal text must not outlive the forget on either schedule). The plan persists as `forget_run#<id>` in `twashta-sync`; all subsequent steps execute from the plan, never by re-querying state that earlier steps have already destroyed. Crashed forgets resume from the plan, idempotently.

1. **Fact versions** (`twashta-facts`): every version item whose provenance references the forgotten doc is deleted — found via **GSI-source** (see key design), not a scan. If one of them is the *current* version, the same transaction flips the `CURRENT#` pointer to `pointer_state: vacated` (`vacated_reason: source_forgotten`); the prior version is **not** auto-restored — its truth is no longer corroborated, so the vacated fact lands in **Needs Review** for a human decision (restore prior, or vacate permanently).
2. **Conflicts** (`twashta-conflicts`): open conflicts whose held side came from the doc are closed as `discarded_by_forget`; resolved-conflict records have their content fields redacted (IDs and timestamps survive).
2b. **Materialized actions** (`twashta-actions`): via the `materialized_action_id` reverse links captured in the preflight plan (step 0) — the doc's provenance entries are removed and redacted; open actions left with zero sources move to `status: review` / `review_state: source_forgotten` for keep-or-cancel. Completed actions keep their tombstone.
3. **Pinecone vectors** (tracked per-doc in the manifest as `pinecone_chunk_ids`) — removed.
4. **Chunk text** — the doc's chunk file under `_compiled/chunks/` deleted (the manifest records the chunk file per doc; raw text is a deletion surface, not just the vectors pointing at it).
4b. **KB-owned raw source** — if the doc's source file lives under `twashta-kb/_raw/` (captured snippets, session transcripts, anything dropped into the intake area — the KB owns these, unlike external source folders), the source file itself is deleted. Forgetting a captured prompt must not leave the most sensitive copy — the raw transcript — alive while removing only its derivatives. External-folder originals are the user's files and are never touched; the printed revision-purge checklist covers both classes.
5. **Summary file** — deleted; affected entity pages recompiled without the doc's facts.
5b. **Residual signals** — the preflight plan's `signal#` rows deleted immediately (not left to TTL).
6. **Manifest** — entry marked `forgotten` (blocks the same doc id) **and the entry's raw content hash is content-tombstoned** (blocks the SAME content re-entering under a NEW doc id — e.g. an external Drive file re-uploaded with a fresh id, where there is no KB-owned raw file for the pre-ingest path to tombstone). The manifest entry retains this content hash separately from `source_fingerprint` (which folds in the doc id and isn't reversible) precisely so forget can content-tombstone at the content level, as right-to-forget requires.
7. **Event log** — `DOC_FORGOTTEN` appended (content-bearing prior events redacted only with `--redact-events`).

Project-level forget tears down the project's Pinecone namespaces and deletes its DynamoDB items by the cheapest available path per table: `twashta-actions`, `twashta-conflicts`, and `twashta-attention` (four known surface partitions) — direct partition queries. **`twashta-sync` is deleted last, after every other teardown step completes**: it holds the forget run's own resume state (`forget_run#<id>`), the sync lock, and pending/replay/replacement records — deleting it mid-teardown would destroy the very state a crashed project-forget needs to resume from. `twashta-events` (PK `project#entity`) is enumerated via **GSI-time** (PK `project`) which yields every event key for the project. `twashta-action-sources` (PK `project#action_id`) is enumerated via **GSI-project** (PK `project`) — every provenance item for the project in one query, no need to know action ids first. `twashta-facts` (PK `project#entity`) is enumerated by walking the project's manifest: every doc's `source_doc_id` → GSI-source → fact items; entities with no surviving docs are caught by a final paginated scan filtered on the `project#` PK prefix — acceptable because project deletion is a rare, offline operation, and the scan is bounded to one project's lifetime of facts.

What `forget` can and cannot reach — stated honestly, because "deleted" has edges:

- **Pinecone**: vector deletes are accepted immediately; serverless index cleanup is eventual but the vectors are unqueryable from the moment of deletion. No copy survives.
- **Voyage AI**: nothing to delete — under zero-retention terms, chunks are transient at embedding time and never stored.
- **Drive version history & trash**: deleting or rewriting summary, wiki, **chunk-text files** (`_compiled/chunks/*.jsonl`), **and KB-owned raw intake files** (`_raw/snippets/`, `_raw/prompts/` — these and the chunk files hold raw document text, the most sensitive artifact class) creates new revisions; old revisions and trashed files persist under Drive's own retention. True purge requires the file owner to delete prior revisions / empty trash — `kb forget` prints a checklist of the specific files needing manual revision-purge (chunk files included) rather than pretending it did this. **Deletions that happen OUTSIDE `kb forget` are surfaced too**: a capture's compare-after-write rollback (a stale `kb feed`/`fathom pull` racing a forget) prints a purge note at the time, and sync's self-heal of a tombstoned orphan records a **durable** `pending_manual_purge` entry in the manifest that `kb sync` prints and `kb status` lists — persisted **before** the destructive delete (record-before-delete, like forget), so a crash after the delete still has the obligation; the file is never erased while silently leaving its revisions unlisted. The operator closes the loop with `kb purge-ack <path>` (or `--all`) once the Drive revisions/trash are purged, so the obligation is durable until acknowledged rather than nagging forever. (On the fully-local backend an unlink leaves nothing behind, so there is no obligation and nothing is recorded.)
- **Google Chat**: past notifications that quoted the content remain in the space per Workspace retention policy; delete manually if the subject matter requires it. (Mitigation going forward: notifications carry entity slugs and summaries, not verbatim content.)
- **Event log redaction**: by default the log keeps fact *values* for auditability. `kb forget --redact-events` additionally rewrites the affected events' content fields to salted hashes — the tombstone and timeline survive, the content does not. Required when the deletion subject is a person's identity (GDPR-style erasure) rather than just a document.
- **Drive duplicate-name concurrency (Drive backend only — the fully-local store is immune)**: Drive permits duplicate names, and the lock-free capture path (`kb feed`/`fathom pull`/MCP `ingest_snippet`) does find-then-create without a transaction. This is handled so erasure stays complete: `write_text_by_path` collapses duplicate *files* (updates one, deletes the rest, swallowing 404 on the race); `_ensure_folders` converges concurrent writers on the deterministic (min-id) folder when a duplicate *folder* exists; and **read, listing, AND deletion all handle duplicates** — `list_names_by_path` and `delete_by_path` resolve *all* matching parent folders (`_resolve_dirs`) and visit each, and `read_text_by_path` resolves divergence per the file's mutability class. There are TWO mutable KB files that can diverge under a concurrent lock-free write: `_manifest/processed_docs.json` and — since transcripts are now keyed on `meeting_id` and overwritten on a Fathom correction — `_raw/transcripts/<meeting>.txt`. The manifest is read **STRICT (fail closed)**: two divergent `_manifest/` folders have no authoritative version, so silently picking one could drop the other's tombstones and resurrect forgotten content — read raises `KBDivergenceError`. A transcript is read **lenient**: a divergent pull-race resolves to the **write-convergent (min-folder) copy** — the same copy the next write overwrites — rather than bricking sync. The divergent bodies need NOT be near-identical (a correction racing a prior pull is *designed* to differ), so lenient resolution can ingest a stale pre-correction body for the *one* sync that reads mid-divergence; it self-heals the next sync (the next pull converges the copies) and it can **never resurrect forgotten content**, because what may be ingested is gated by the strict-read manifest's tombstone check, not the lenient body. Two further guarantees keep divergence safe past a forget: `delete_by_path` spans every copy (no shadow stranded), and `kb forget` content-tombstones the body hash of **every** divergent copy (both the bare and `sha256:` forms), so a forgotten meeting's shadow body is also un-re-pasteable. Recovery is in-product, not manual Drive surgery: `kb repair-manifest` reads all copies, **union-merges** them (`Manifest.reconcile` — union of content tombstones and work queues, and `forgotten` always wins over `processed` per doc, so the merge can never resurrect erased content), then **consolidates write-before-delete**: the merged copy is made durable in the canonical (`min`-folder) location *first*, and only then are the stale duplicates removed (`consolidate_by_path`). A delete-all-then-write would leave a crash window with NO manifest — which reads as empty and drops every tombstone, the exact erasure regression repair exists to prevent; with write-before-delete a crash mid-repair leaves the merged copy plus some stale duplicates (still divergent → simply re-run), never a window without a live copy. `kb status` is the one command that *survives* divergence (it catches the error and prints the reconcile instructions) so the operator always has a working diagnostic. The pending work-queues are serialized sorted+deduped, so two semantically-equal manifests are byte-equal and divergence never false-positives on ordering. Content-addressed paths (`_raw/...`, chunks) have byte-identical duplicates that collapse to one copy and read normally; a single copy — including an *orphan* living only in a shadow folder (the tombstone self-heal case, which must *see* it to reclaim it) — reads fine. Reads/deletes also exclude folders that happen to share a file's leaf name (so a read never downloads a folder). All Drive KB-store ops funnel through six leaf primitives (with server-side `name=` filtering preserved so targeted lookups don't refetch a whole directory), so this duplicate-folder traversal is unit-tested against an in-memory fake — including a reversed-listing variant that proves read/write pick the same copy regardless of Drive's unspecified result order (`tests/test_drive_kb.py`). One best-effort residual: **Google-native re-upload** — forget content-tombstones the doc's hash, byte-stable for binary files (Drive md5) but only best-effort for Google-native docs, whose hash is over *exported text*, so re-typing/re-importing can normalize formatting to a different hash and slip past the tombstone (binary re-upload, the common case, is blocked). The fully-local `LocalKBStore` (the hard-MVP backend) has none of these: single filesystem path per name, no duplicate-name semantics.

Default retention: source docs live in your Drive under your control; KB artifacts persist until explicitly forgotten; CloudWatch logs 90 days; Chat notifications per Google Workspace policy.

**Deletion-ordering invariant (record/write-before-delete).** The recurring hazard in an erasure system is destroying a durable artifact *before* its replacement or its follow-up obligation is itself durable — a crash in the gap loses state and can resurrect forgotten content. Every destructive site is held to the rule: *persist the replacement or obligation first, then delete; gate each destructive write on the sync lease.* Audited sites:

| Site | Destroys | Made durable first |
|---|---|---|
| `forget` chunk-dir + raw delete | chunk/raw files | `record_for_purge` persisted to the run record; content tombstone persisted before the raw delete |
| sync self-heal (`_drop_tombstoned`) | tombstoned raw orphan | `queue_manual_purge` + `save_manifest` **before** the delete (record-before-delete) |
| sync chunk-GC drain | old-revision chunk files | queued in `pending_chunk_gc`, persisted by the manifest save **before** the drain deletes |
| `repair-manifest` (`consolidate_by_path`) | stale duplicate manifests | merged copy written to the canonical location **before** any duplicate is deleted (write-before-delete) |
| Drive `write_text_by_path` dup-collapse | duplicate files | the canonical copy is updated/created **before** its duplicates are deleted |

Two paths are deliberately outside the *durable* invariant and surface **interactively** instead, with reasons: the lock-free **capture rollback** (`kb feed`/`fathom pull` undoing a write that raced a forget) is system-state-consistent after rollback — it can't write the manifest (no lock) and deferring the delete to sync would regress erasure latency — so its Drive-revision residue is printed, and any crashed orphan is still reaped durably by the next sync's self-heal. And **prior-revision residue in Drive trash** (from earlier replacements/rollbacks) falls under the "empty trash" caveat above — `kb forget` reports current-revision artifacts; older revisions live in Drive's own retention and auto-purge. On the fully-local backend none of the Drive-residue caveats apply (an unlink leaves nothing behind).

---

## 16. Technology Stack

### Core Principle: Claude CLI by default, API where reliability demands it

The `anthropic` Python SDK bills per token; the `claude` CLI runs on subscription. The default routes all LLM inference through the `claude` CLI as a subprocess — the Python scripts orchestrate inputs and parse outputs; Claude does the thinking.

The honest trade-off: the CLI is built for interactive use. For *unattended* runs (scheduled sync on launchd or EC2), the API is more robust — proper retries, rate-limit handling, no dependency on a logged-in session. The provider is therefore configured **per mode**, not globally:

```bash
# .env
LLM_PROVIDER_INTERACTIVE=claude_cli    # kb ask, kb draft, kb agent — you're at the keyboard
LLM_PROVIDER_BATCH=claude_cli          # manual kb sync runs — you're present to see failures
LLM_PROVIDER_SCHEDULED=anthropic_api   # any unattended run (launchd/EC2) — non-negotiable
                                       # default: retries, rate-limit handling, no session
                                       # expiry. kb schedule enable refuses claude_cli here
                                       # unless --i-accept-unattended-cli is passed.
```

The rule is **presence-based**, because `kb sync` is the authoritative compiler of facts, actions, and conflicts — a logged-out CLI or malformed CLI output during an unattended run silently corrupts freshness. When you run sync manually, `claude_cli` is fine: you see the failure and re-run. The moment a scheduler runs it, the API profile applies. Same prompts, same pipeline, different transport.

**With the defaults, the only paid services are Voyage AI (embeddings, ~$5–10/mo), Pinecone (free tier), and App Runner (~$5–10/mo). LLM inference costs nothing beyond the existing Claude subscription.**

### Stack

| Component | Choice | Justification |
|---|---|---|
| Language | Python 3.12 | Richer ecosystem for Drive, Pinecone, Voyage AI, AWS SDK |
| **LLM inference** | **`claude` CLI subprocess** | Subscription — no per-token charges. Python orchestrates; Claude thinks. |
| Model (main) | `claude-sonnet-4-6` | Passed as `--model` flag to `claude` CLI |
| Model (fast tasks) | `claude-haiku-4-5` | Passed as `--model` flag; faster for classification and extraction |
| Embeddings | Voyage AI `voyage-3-large` | Anthropic-recommended; best recall on enterprise prose. Called from Python directly (not via Claude). |
| Vector DB | Pinecone (serverless, free tier) | Fully managed, stateless REST client — no local disk state to manage |
| Knowledge graph | graphify skill (existing) | **Optional enrichment, skipped in MVP if it slows anything** (Section 5) — adds community/cluster views when present; the pipeline is complete without it |
| KB storage | Google Drive (Markdown) | Cloud-native, human-readable, version history, team-visible |
| Drive API | Google Drive API (Python) | Read + write; service account for scheduled jobs, OAuth for interactive CLI |
| Meeting transcripts | Fathom REST API | Already deployed; REST (not MCP) so capture works from unattended sync and plain CLI |
| Email (now) | `feed.py` — manual snippet paste | Teams/Outlook API access pending |
| Email (future) | Microsoft Graph API | Teams + Outlook when org permits |
| **Sync trigger** | **Manual `kb sync` + Drive push notifications** | `kb sync` is user-triggered. Google Drive push notifications → App Runner webhook → pending-sync flag ensures new files are detected automatically and surfaced at next session. |
| **MCP server** | **AWS App Runner** | Container on your existing AWS account. Public HTTPS endpoint, always-on, supports SSE. **Reads** (Pinecone search, wiki/manifest fetch) **+ lightweight writes** (stage drafts, add/update actions, capture snippets to `_raw/`, resolve conflicts). No LLM calls — all inference stays in `kb sync` on the Mac. ~$5–10/mo. |
| Notifications | Google Chat webhook | Conflicts, digests, draft-ready alerts |
| Claude Code integration | AWS App Runner MCP server + CLAUDE.md | KB available from Claude Code, claude.ai web, or any MCP client — accessible from anywhere |
| Agent orchestration | Tactician/Vector pattern | **Post-MVP** (Phase 3-post) — MVP workflows are structured CLI pipelines; two-phase orchestration (Tactician plans, Vector pool executes) arrives after the memory/investigation loop is trustworthy |

### Execution Map

```
WHERE IT RUNS            WHAT RUNS THERE                      HOW CLAUDE IS CALLED
─────────────────────    ──────────────────────────────────   ─────────────────────────────
Mac (interactive)        kb sync, kb ask, kb draft, kb agent  claude CLI subprocess (free)
AWS App Runner (always)  MCP server: RAG reads + light writes NOT called — no inference
                         (drafts, actions, snippet capture)
EC2 (optional, Phase 4)  Automated kb sync                    LLM_PROVIDER_SCHEDULED —
                                                              anthropic_api (presence-based
                                                              rule: unattended = API)
```

### How the `claude` CLI subprocess works

All LLM calls are made by invoking the `claude` CLI as a child process. The Python layer handles file I/O, API calls to Pinecone/Voyage/Drive, and result parsing. Claude handles all reasoning.

```python
# kb/llm.py
import subprocess

def call_claude(
    system_prompt: str,
    user_message: str,
    model: str = "claude-sonnet-4-6",
    output_format: str = "json",  # or "text"
) -> str:
    result = subprocess.run(
        [
            "claude", "--model", model, "--print",
            "--output-format", output_format,
            "--system-prompt", system_prompt,   # real system prompt, not stdin
                                                # concatenation — the summarizer and
                                                # fact normalizer depend on strict JSON
        ],
        input=user_message,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode != 0:
        raise RuntimeError(f"claude CLI error: {result.stderr}")
    return result.stdout.strip()
```

The full implementation adds streaming output (for long compilation runs) and auto-resume on non-zero exit.

---

## 17. Implementation Phases

### The MVP Cut

**The MVP is an executive memory + investigation assistant — not the full autonomous workforce yet.** Do fewer workflows, but make them trustworthy. If `kb today`, `kb missed`, and `kb investigate` work with citations and source files, the product is already valuable.

**MVP product surface** (the complete command set at launch):

```bash
kb sync                         # ingest new Drive/Fathom/snippet/session data
kb today                        # daily priorities
kb missed --since yesterday     # what changed / what slipped
kb followups                    # who I owe, who owes me
kb investigate "<issue>"        # reconstruct issue with files + evidence
kb draft "<message goal>"       # stage draft, never send
kb review                       # resolve conflicts / uncertain facts
```

(`kb trace` ships alongside `investigate` — same plumbing, pure data, no extra cost. `kb feed` and `kb session ingest` ship as intake paths under `kb sync`'s umbrella.)

**MVP core promise** — you can ask, and get a useful, cited, confidence-aware answer:

> *What should I look at today? What did I miss yesterday? This issue came up — what happened, what files matter, who do I ask, and what should I send?*

**MVP must include** (all already specified in this document):

1. **Cloud-native ingestion** — Drive source folders, Fathom transcripts, `kb feed` pasted emails/chats, `kb session ingest` (Section 4)
2. **Chronological processing** — transcripts by content date, other files by file-created metadata (embedded before Drive `createdTime`); `document_event_date` separate for timeline reasoning (Section 4)
3. **Fact extraction with epistemic status** — DECIDED / ACTION / PROPOSED / QUESTION / SPECULATIVE / REJECTED, plus conflict *detection* as the collision outcome (Section 5)
4. **Canonical fact store** — `twashta-facts`: current pointer per fact, version history, provenance + evidence refs, no blind overwrites (Section 10)
5. **Action/cadence tracker** — task / reminder / waiting_on_other / email_follow_up; follow-up clocks start only at `kb mark-sent` (Section 8)
6. **Tiered retrieval** — Tier 0 canonical facts, Tier 1 wiki, Tier 2 summaries, Tier 3 labeled raw excerpts (Section 6)
7. **Daily operating loop** — `kb today` / `kb missed` / `kb followups`, ranked by the priority score (Section 2)
8. **Investigation mode** — the nine-part investigation contract (Section 2)
9. **Draft staging** — Drive-stored, never auto-send, reviewer notes + citations, stale-KB warning (Sections 7, 10)
10. **Review queue** — conflicts, low-confidence facts, transcript-derived ACTION/DECIDED, session-derived facts; promotion only after review (Sections 5, 14)

All seven DynamoDB tables ship in the MVP — each is load-bearing for the surface above (`twashta-sync` holds the sync lock and pending flags `kb missed` reads; `twashta-action-sources` is the provenance `kb followups` trusts; `twashta-attention` is what makes "since you last looked" true).

**MVP explicitly defers**:

- Full email/Graph/Gmail integration (manual `kb feed` + `kb mark-sent` instead)
- Auto-send (never, at any phase)
- Multi-user permissions
- Calendar integration (`kb brief --meeting` and `meeting_brief` move post-MVP)
- `kb issue` triage packets (post-MVP — `kb investigate` covers the deep case)
- graphify (already optional; skip if it slows MVP)
- **Complex autonomous multi-agent chains** — the Tactician/Vector orchestration (Section 7) is post-MVP; MVP workflows are structured CLI pipelines
- Automated scheduled sync — enable only after manual `kb sync` is proven reliable

**MVP architecture flow**:

```
Google Drive / Fathom / pasted snippets / Claude sessions
        ↓  kb sync
normalize docs + resolve dates (processing order vs. event dates)
        ↓
Claude extraction: facts, actions, summaries, evidence (review gates apply)
        ↓
DynamoDB: facts · actions · action-sources · conflicts · events · sync · attention
        ↓
Drive: compiled wiki, summaries, chunks, drafts (human-readable layer)
        ↓
Pinecone: embeddings + ID-only metadata
        ↓
CLI / MCP: today · missed · followups · investigate · draft · review
```

**MVP success criteria** — on the real historical corpus, reliable answers to:

1. "What needs my attention today?"
2. "What did I miss yesterday?"
3. "Who owes me something?"
4. "What do I owe others?"
5. "This issue came up. Reconstruct the story with source files."
6. "Draft the response, but show me why."

**Build order** (the phases below execute in this sequence):

| # | Deliverable | Phase |
|---|---|---|
| 1 | `kb sync` + Drive ingestion + Fathom/manual snippets | Phase 0 |
| 2 | Fact/action extraction with provenance + review gates | Phase 1 |
| 3 | DynamoDB state model: all seven tables — facts, actions, action-sources, conflicts, events, sync, attention | Phase 0–1 |
| 4 | Compiled wiki + Pinecone retrieval | Phase 1–2 |
| 5 | `kb followups` | Phase 3 |
| 6 | `kb today` | Phase 3b |
| 7 | `kb missed` | Phase 3b |
| 8 | `kb investigate` | Phase 3b |
| 9 | `kb draft` | Phase 2 |
| 10 | Eval fixture corpus | Phase 5 |

The phase definitions below carry the full detail; where a phase includes deferred items (Tactician/Vector chains, meeting briefs, scheduled sync), those are **post-MVP within that phase** and the MVP path through each phase is the build-order row above. The MCP server itself is *in* the MVP — the MVP command-equivalent tools (`daily_brief`, `missed_signals`, `investigate`, `list_pending_actions`, draft and review tools) **plus the supporting primitives** they compose from (`search_kb`, `get_entity`, `trace`, `mark_viewed`, `ack_brief_item`, …) — so Phase 4's App Runner deployment lands on the MVP path even though its automation items (Drive push, channel renewal) can trail.

### Phase 0: Foundation (3–4 days)

**Goal**: Python project with Drive auth, Pinecone setup, fingerprint-based idempotency, basic file reading, Fathom integration.

**Repository**: `github.com/nilubhatt/twashta` — local working copy at `/Users/nil/work/code/twashta`, pushed to GitHub as it evolves.

**Dependencies to install**:
```
voyageai pinecone google-auth google-api-python-client boto3 fastapi uvicorn anthropic openai
```
(LLM SDK installed only if `LLM_PROVIDER != claude_cli`; `claude` CLI must be on PATH for default setup)

**What to build**:
- `config.py`: loads `.env` + `twashta.yaml` (projects, folders, providers, templates)
- `dynamo.py`: table creation (`twashta-facts`, `twashta-actions`, `twashta-action-sources`, `twashta-conflicts`, `twashta-events`, `twashta-sync`, `twashta-attention` with GSIs per the key design), conditional-write helpers, version-retry wrapper, transactional supersede/revert/promote, provenance link/remove/refresh transactions, attention cursor/ack operations, mirror export to Drive `_manifest/*.json`
- `manifest.py`: two-tier fingerprint check (revision metadata guard → content hash), `processed_docs.json` read/write (Drive, single-writer)
- `drive.py`: Google Drive API client — list with `headRevisionId`/`version`, export text, resolve dates
- `ingest.py`: main ingestion CLI — scan folder, resolve dates with confidence, sort oldest-first, skip processed, normalize docs, emit `DOC_INGESTED` events. Bounded-streaming two-pass: pass 1 spools each doc to its chunk file (raw text dropped immediately, peak memory = one doc); pass 2 sorts the metadata-only `StagedDoc`s by date and commits manifest + events. **Both passes are gated by `abort_check()`** — including each pass-1 chunk write, since chunk text is a lock-protected Drive artifact. `abort_check()` trips on either lease-loss signal (heartbeat-failure flag OR local lease deadline; see §"Global sync lock"), so even a whole-process suspend past the lease is caught on resume before any write. Combined with **revision-addressed chunk files** (each revision is a distinct path), a stale runner cannot overwrite a newer lease-holder's chunks. Sync finalization (pending consume, cursor recompute, mirror export) is likewise gated per write, as it remains inside the locked critical section.
- `chunks.py`: chunk text writer/deleter — writes **revision-addressed** files `_compiled/chunks/{doc-slug}/{revision-slug}.jsonl`, records the current revision's file + line IDs in the manifest; SOURCE_REPLACED writes the new revision's file and retires the old one *after* the manifest pointer advances (readers stay consistent). The retired path is the one the **prior manifest entry recorded** (authoritative — so a legacy flat path written before revision-addressing is retired too, not a recomputed path that wouldn't match). Retirement is **crash-safe**: the old path is queued in the manifest's `pending_chunk_gc` list (persisted atomically with the pointer advance) and drained — deleted — after the save; a crash mid-drain leaves the queue persisted so the next sync reclaims the orphan (the cheap guard would otherwise skip the advanced doc forever, stranding prior-revision raw text). `kb forget` deletes the entry's recorded `chunk_file`, the whole per-doc directory (every revision + any orphan), AND drains the manifest's `pending_chunk_gc` queue (catching a legacy flat path or crashed-drain leftover that lives outside the directory) — so no old raw text survives a "successful" forget unreported
- `replacement.py`: SOURCE_REPLACED cascade, resumable via `replacement_run_id` step checklist in `twashta-sync`. **Phase 0 retires only the artifact classes Phase 0 produces — chunk rewrite + manifest advance.** The fact/conflict/action/signal retirement steps (pointer-safe swaps, GSI-source sweep, conflict closure, summary replacement) are a registered retirement registry that records `na:no_store` until those stores exist; they go live in **Phase 1** when fact extraction lands. The cascade is "complete" relative to the artifact classes currently produced.
- `fathom.py`: Fathom **REST API client** — pull transcripts by meeting ID into `_raw/transcripts/` (capture `fathom_api`, verified). Deliberately *not* the Fathom MCP server: MCP requires an interactive Claude session, and transcript capture must work from unattended sync and plain CLI runs; captured transcripts register pending-sync rows like any intake. Every transport/decoding failure (HTTPError, URLError, timeout, non-JSON body) is normalized to `FathomError` so callers handle one exception type. **The Fathom-known meeting date is stamped into the captured transcript's header** (`Meeting date: YYYY-MM-DD`, from the API response). KB-owned `_raw/` intake has no Drive `createdTime` to fall back on, so without this a backfilled meeting whose date isn't literally in the title/body would order by *ingestion day*; the stamped explicit date lets content extraction resolve the meeting date HIGH-confidence — honoring "transcripts order by meeting date." If the API supplies no date, capture omits the line and chronology defers to content extraction / ingestion day (the documented fallback) — and only unambiguous occurrence fields are accepted (`scheduled_start_time`/`started_at`/`recording_start_time`/`start_time`/`meeting_date`); a record-creation `created_at` or a bare `date` is rejected so it can't masquerade as a HIGH-confidence meeting date. The transcript's **identity is the MEETING, not a content snapshot** — the path/`source_doc_id` is keyed on `meeting_id` alone (`_raw/transcripts/{sha256("fathom:"+meeting_id)[:16]}.txt`), and the transcript **content hash is the content revision**. This is deliberate and mirrors the Drive-doc model: a Fathom correction/edit overwrites the meeting's stable file, so the SAME `source_doc_id` sees changed content → `classify_content` returns `replaced` → the **replacement cascade** retires the prior revision's facts/chunks (§"Conflict Detection") instead of forking a duplicate that leaves stale facts live. Capture dedups on content (identical body → no-op; changed body → overwrite). Forget is therefore **by meeting**: forgetting the meeting's `source_doc_id` blocks every future version (any edit, any header change), not just one text snapshot — closing the resurrection where a slightly-changed re-pull would otherwise re-enter. (Snippets, by contrast, stay content-addressed and immutable — there is no stable "snippet id" to key on, and a re-paste of different text genuinely IS a new snippet.) The stored file still carries the header for date extraction; the chunk is revision-addressed by the content hash so the replacement retires the old revision's chunk.
- `forget.py`: `kb forget --source` cascade, resumable via `forget_run#<doc>` step checklist in `twashta-sync`. **Phase 0 retires only the artifact classes Phase 0 produces** — deletes the chunk file, the KB-owned raw intake file (`_raw/...`), and the pending row, tombstones the manifest entry (blocks re-ingestion) and the content hash (blocks re-paste), and emits `DOC_FORGOTTEN`; external Drive originals are never touched. The fact/conflict/action/signal/summary/vector retirement steps are the same registered registry as `replacement.py`, recorded `na:no_store` until those stores exist (live in **Phase 1**). Handles both the pre-ingest short-circuit (no manifest entry — also deletes the deterministic orphan chunk path so a doc that crashed mid-ingest can't leave raw text behind) and the full path; returns a manual revision-purge checklist for the deleted files since Drive retains old revisions. **Runs under the same global sync lock as `kb sync`** (the manifest is a single-writer artifact — a lock-free forget would race a concurrent sync and lose the tombstone, resurrecting the content). The entry tombstone (`mark_forgotten`) is written **last** among the destructive steps, so "entry forgotten" durably implies the chunk/raw deletes already ran — the invariant the already-forgotten short-circuit depends on. (Writing it first would break that: a post-tombstone crash on the lock-free `--no-lock`/local path, which has no run record, would let the next `kb forget` short-circuit to `already_forgotten` and abandon the deletes.) The crash-window resurrection is closed differently: **`chunk_delete` and `raw_delete` are NOT checkpoint-skipped on resume — they re-run** (idempotent: deleting a gone file is a no-op; the per-doc chunk-dir wipe reclaims whatever is there). So if forget crashes mid-cascade and, before it resumes, a lock-free recapture (different synthesized body, same stable path) + a racing sync re-create the chunk, the resumed dir-wipe reclaims it rather than stranding forgotten raw text. Because the deletes run *before* the tombstone, they always see the original entry (with its `chunk_file`, including a legacy flat path), never a post-tombstone stub. The **content tombstone is complete on every path**: the raw-delete step tombstones the body hash of *every* divergent raw copy (a now-mutable transcript can leave shadow copies with different bodies), and the entry-tombstone step completes **both** hash forms (bare + `sha256:`-prefixed) from the recorded `content_hash` — so even when the raw file was already consumed (no body left to hash), capture's bare-hash pre-check still matches and a re-pull/paste of the identical content is refused. Each manifest mutation is **persisted before its run checkpoint advances**, so a crash between mutation and the save can't let a resume skip re-tombstoning. The run record is loaded *before* the already-forgotten short-circuit, so a crash between the manifest tombstone and the `DOC_FORGOTTEN` emit resumes and still emits the event rather than no-opping. Retirement hooks are gated by `abort_check()` immediately before invocation (a lost lease can't mutate retirement state before the checkpoint aborts). `--redact-events` is recorded `na:no_store` in Phase 0 (events carry only metadata, nothing to redact) and the CLI says so honestly instead of claiming redaction; a registered `redact_events` hook performs the real rewrite once the fact store lands

**Setup checklist**:
- [ ] Google Drive API credentials (service account JSON, download from Google Cloud Console)
- [ ] Pinecone account (free tier) + API key + create index
- [ ] Voyage AI API key
- [ ] AWS: DynamoDB tables created (via `dynamo.py` bootstrap), ECR repository + App Runner service later in Phase 4 (existing `~/.aws/` credentials)
- [ ] Google Chat space + webhook URL

**Deliverable**: `kb ingest --folder "Meetings"` runs, reads docs oldest-first, logs "0 files to process" on second run (idempotency verified).

---

### Phase 1: Knowledge Compilation (1 week)

**Goal**: Per-doc summaries with epistemic tags, entity pages in Drive, Pinecone embeddings — plus *optional* graphify enrichment (skipped without consequence if it slows the MVP).

**What to build**:
- `summarize.py`: Per-doc Summarizer Agent (Haiku) — epistemic status extraction, JSON output
- `facts.py`: Fact normalizer — maps extractions onto `{entity, property, value, scope, kind, valid_from}` against the controlled vocabulary (aliases + embedding-similarity guard); deterministic evidence anchoring (quote → offsets → evidence_hash); writes fact versions via lifecycle transactions with **re-extraction divergence detection** (key exists + different value/status/schema_version → review, never silent no-op or overwrite); records `extraction_schema_version`
- `materialize.py`: ActionMaterializer — accepted ACTION facts → `twashta-actions` items keyed `act#<semantic_key>#<instance_key>` (`task` for self, `waiting_on_other` for others). **Every action write is a transaction over all three item classes** (canonical row + `aid#<semantic_key>#<action_id>` identity marker + `ent#<slug>#<action_event_date>#` entity markers — per the Action Materializer section and key design, which are authoritative over this checklist). **Decision order reads `begins_with(aid#<semantic_key>#)`** (finds ULID-keyed prompt actions too): provenance-present → no-op; open instance + same/absent due window → append provenance; open instance + **different period/due window → review**; only-closed → new instance. Bounded on-item provenance (latest-20 cache, `twashta-action-sources` ledger fallback, `sources_count` invariant via conditional link/remove transitions; `ACTION_SOURCE_*` events are narrative audit only); `action_identity` (incl. `period`) persisted for all actions — prompt-created included; near-duplicate guard against open actions (verb aliases + embedding similarity, ambiguous → review); `materialized_action_id` reverse links; Needs-Review ACTIONs materialize on promotion; `sources_count == 0` → `status: review`; signal reconciliation hooks
- `conflicts.py`: Conflict detector — fact_id+scope collision check, succession classifier (explicit/implicit/ambiguous), writes HOLDs to `twashta-conflicts`, supersedes to `twashta-events`
- `compiler.py`: Entity Page Compiler (Sonnet) — creates/updates wiki pages in Drive (Current State / Open Proposals / Needs Review / History sections)
- `delta.py`: Delta updater — determines which entity pages to recompile for each new summary; detects late-arriving docs (`document_event_date < last_compiled_through`) and hands off to the replay runner
- `replay.py`: staged replay runner — plan → `replay_run_id` in `twashta-sync` → per-fact pointer-swap transactions → completion marker; resumable after crash (each swap conditions on expected pointer state)
- FACT_SPLIT transaction in `dynamo.py`: vacate original-scope pointer + create two scoped versions/pointers atomically (used by `both_valid` resolution)
- `embed.py`: Voyage AI embedding pipeline — chunks summaries, upserts sparse+dense to Pinecone with metadata
- `graphify_runner.py`: **Optional enrichment** — probes for the graphify skill at startup (per `graphify.enabled: auto` in `twashta.yaml`); when present, runs it as a subprocess **on the current sync batch's staged normalized text only** (never on `_raw/` wholesale — the cloud-native/incremental guarantee in Section 5 forbids bulk-processing the tree); logs `graphify: not found — running without graph enrichment` and no-ops when absent

**Deliverable**: `kb sync` runs the ingest→compile pipeline, `twashta-kb/wiki/` populated with living entity pages. Run a second time with no new docs → no changes. Upload a new transcript → only that transcript's entity pages are updated.

---

### Phase 2: Retrieval + Action Intelligence (1 week)

**What to build**:
- `retrieval.py`: Tiered retrieval — `twashta-facts` Tier 0 lookup (CURRENT# pointers), Pinecone sparse-dense hybrid search, entity-expansion second pass from hit metadata, **chunk text hydration** (resolve `text_ref` → batched Drive reads of `_compiled/chunks/*.jsonl`), sensitivity filtering (`include_sensitive` gate), recency rerank within tier, stale-state surfacing in every response and in the assembled context package (`kb_stale` from the `pending_cursor` summary row, `recompile_pending` from the recompile queue, `replay_in_progress` from active run items in `twashta-sync`; Tier 0 wins on disagreement)
- `budget.py`: Context budget manager — assembles retrieved chunks within 60k token ceiling
- `classify.py`: Intent Classifier (Haiku) — structured output: intent, entities, context_query
- `research.py`: Research Agent (Sonnet) — RAG retrieval → cited brief
- `draft.py`: Email Draft Agent (Sonnet, adaptive thinking) — composes draft bodies; persistence exclusively via `draftstore.py`
- `draftstore.py`: the **single** draft persistence path (used by CLI, agent chains, and the MCP server) — YAML front-matter generation, `kb_stale_warning` stamping, `block_stale_drafts_hours` refusal for high-stakes drafts (`allow_stale` override, logged), reconciliation registration
- `feed.py`: Manual snippet intake — auto-detect type, extract date, ingest via normal pipeline
- `session_capture.py`: `kb session ingest [file|--last]` — **project attribution mandatory, fails closed** (`--project` → cwd CLAUDE.md mapping → refuse); stores the **full conversational transcript** (mechanical tool-noise strip, no lossy LLM pass) as the raw doc in `_raw/prompts/`, transcript-hash dedup, normal pipeline from there; `--excerpt-only` documented as a privacy tradeoff (missed facts unrecoverable); `source_capture_method: claude_session` (Needs-Review-only authority); sets pending-sync flag; optional SessionEnd hook template
- `ask.py`: Interactive CLI — classify prompt → retrieve → research → terminal output

**Deliverable**:
```bash
kb ask "what has the auditor asked about access controls?"
# → Cited brief from KB

kb draft "reply to auditor about CC6.1 evidence"
# → Draft at twashta-kb/_actions/drafts/2026-06-11-cc6.md

pbpaste | kb feed
# → Snippet processed through the full pipeline immediately (Mac has the
#   claude CLI — unlike MCP ingest_snippet, which is capture-only)
```

---

### Phase 3: Cadence + Review + Notifications (1 week — MVP)

**What to build (all MVP)**:
- `cadence.py`: action CRUD against `twashta-actions` (conditional writes, version retry), state machine transitions (`awaiting_send → followup_pending → draft_ready → ...`, snooze/restore), `kb mark-sent`, `kb track-draft`, `kb followups`, and draft↔action reconciliation in sync (untracked drafts / `draft_missing` flags)
- `digest.py`: Daily Digest — GSI-due query for `followup_pending`, unsent-draft nudges, conflicts + Needs Review + supersessions since last digest, writes digest doc
- `notify.py`: Google Chat webhook client — all notification types
- `resolve.py`: resolution CLI for *both* queues — conflicts (`kb conflicts --review`, `kb resolve`, conditional against `twashta-conflicts`) and non-conflict review items (`kb review` lists / `kb review resolve <id>` acts on `needs_review` facts, `vacated` pointers, and provisional vocab via GSI-review)
- `factops.py`: direct fact-version operations — `kb fact revert --entity <e> --property <p> [--scope <s>] [--to-version <ulid>]` walks the version chain (no conflict_id needed; supersessions aren't conflicts), executes the mirror transaction, logs the event, and runs reverse signal reconciliation (`SIGNAL_REOPENED` where the reverted state was a signal's basis or cover)

**Deliverable (MVP)**: `kb followups` answers "who owes whom" from real data; `kb review` resolves conflicts and uncertain facts; `kb sync` runs the full ingest → compile → digest sequence; Chat notifications flow.

### Phase 3-post: Agent Chains (post-MVP — deferred per the MVP cut)
- `tactician.py`: Tactician Agent (Sonnet, adaptive thinking) — multi-step planning → Vector task list
- `vectors.py`: Vector pool — bounded 4-wide parallel execution of specialist agents
- `agent.py`: full interactive agent CLI — classify → retrieve → Tactician → Vector fan-out; `kb agent "<goal>"` free-form orchestration

**Deliverable (post-MVP)**: `kb agent "follow up with Sarah in 3 days"` plans and executes the full chain end-to-end. Until then, the same outcomes are reachable through the structured MVP commands (`kb draft` + `add_action`).

---

### Phase 3b: Executive Operating Layer (1 week)

**Goal**: the product surface from Section 2 — this is what makes Twashta executive amplification rather than a KB with a CLI.

**What to build**:
- `brief.py`: Chief of Staff Agent — `kb today`; gathers actions/staleness/conflicts/reviews/recent ingests, ranks by `priority_weights`, buckets Urgent/Important/Waiting/Risky/FYI, Output Contract per item
- `missed.py`: Missed-Signal Detector — detector runs **in sync** (and via explicit `kb missed --refresh`, persist-before-display); `kb missed --since` is a **read-only view of active signals**; the eight questions cross-referenced against canonical facts and the open action queue; emits review/action candidates only; signal lifecycle reconciliation hooks (action/conflict/review/mark-sent → `resolved` + `covered_by`)
- `triage.py` (**post-MVP**): Issue Triage Agent — `kb issue`; structured packet per the Output Contract, draft staged via DraftStore
- `meeting_brief.py` (**post-MVP**): `kb brief --meeting`; stakeholder cards + open items + prior decisions + talking points draft
- Stakeholder cards: compiler extension rendering people pages with the card fields (facts + action-queue joins)
- Review queue mechanics in `resolve.py`: grouping, auto-expiry (`REVIEW_EXPIRED`), brief filtering, weekly cleanup batches, review-debt in `kb status`
- `investigate.py`: Investigation Agent — `kb investigate` / `kb debug`; deterministic evidence-map/timeline/dependency assembly at the `investigation` budget, strict evidence labels, hypothesis + drift composition via the calling LLM
- `trace.py`: `kb trace --fact|--action|--doc` — pure-data lineage from version chains, provenance ledger, and event log; no LLM
- Output Contract enforcement in all executive-facing agent prompts (brief contract for `kb today`/`kb issue`; the nine-part investigation contract for `kb investigate`/`kb debug`)

**Deliverable (MVP)**: `kb today` produces a ranked, bucketed, evidence-linked brief; `kb investigate "<issue>"` returns the nine-part investigation packet — evidence map with source files, typed timeline, contradictions, hypotheses, files to inspect — with `evidence_truncated` honesty when the budget clips. (`kb issue` and `kb brief --meeting` are the post-MVP additions within this phase.)

### Phase 4: Claude Code MCP + Full Automation (3–4 days)

**What to build**:
- `mcp_server.py`: FastAPI MCP server. **MVP tools**: `search_kb`, `get_entity`, `list_pending_actions`, `add_action`, `stage_draft`, `get_conflicts`, `resolve_conflict`, `list_review_items`, `resolve_review_item`, `revert_fact`, `ingest_snippet`, `kb_history`, `daily_brief`, `missed_signals`, `investigate`, `trace`, `mark_viewed`, `ack_brief_item`. **Post-MVP tools**: `meeting_brief`, `triage_issue`
- AWS App Runner: deploy MCP server container from ECR — always-on HTTPS endpoint
- Global `.claude/settings.json` update: add `twashta` MCP server
- Project-level `CLAUDE.md` template with KB tool documentation
- Drive change detection on App Runner: `changes.watch` registration + webhook handler + channel renewal + 6-hour polling fallback — **sets the pending-sync flag in `twashta-sync` and notifies Chat; it never triggers ingestion itself** (ingestion stays in `kb sync`, per Section 10)

**Deliverable**: Any Claude Code session has live KB access. New files dropped into `twashta-kb/_raw/` are *detected* within minutes (Chat notification + pending-sync flag); ingestion runs at the next `kb sync` — manual, or unattended via the optional `launchd` schedule / EC2 runner if enabled.

---

### Phase 5: Product Evals (starts with Phase 4, ongoing thereafter)

- Fixture corpus: synthetic transcripts/emails with planted facts, obligations, deadline changes, and epistemic traps (`PROPOSED` bait)
- The eval suite from Section 2 — brief completeness, missed-signal recall, evidence-map recall, timeline correctness, contradiction classification, inspection ranking, no unsupported claims in drafts, no duplicate follow-ups, epistemic gating — wired as the release regression harness
- Run on every meaningful change to prompts, scoring weights, or pipeline logic

**Deliverable**: `kb eval` runs the full suite against the fixture corpus; CI-gateable.

---

### Deferred decisions (reviewed, intentionally NOT Phase 0)

These surfaced in an adversarial review and are **deliberate deferrals, not open bugs**. Each is recorded so a future implementer doesn't "rediscover" it as a defect and churn the design.

- **`created_at` / bare `date` stay rejected as the meeting date (NOT a bug).** When a Fathom transcript carries no unambiguous occurrence field, date resolution falls back to content extraction → ingestion day. That is honest LOW-confidence behavior; accepting `created_at` (a record-creation timestamp) as the *meeting* date would manufacture a false sense of historical ordering and could let a backfilled doc out-order real ones in conflict/fact precedence. **If revisited:** add it as a *separate* `record_created_date` fallback at LOW confidence, explicitly barred from conflict/fact precedence — never promoted to "Meeting date". (Reviewed Phase 0; no change.)
- **Fathom source identity stays keyed on `meeting_id` (Phase 1 hardening).** `meeting_id` reuse/collision is theoretically real but provider IDs are stable enough for Phase 0, and a transcript body change correctly classifies as a content `replaced` (the SOURCE_REPLACED cascade), not a fork. **Do not destabilize the current meeting-id identity without evidence Fathom IDs actually collide/reuse.** The real future fix is a first-class **provenance identity** — `{provider: fathom, provider_object_id, provider_workspace/account, observed_title, observed_started_at, content_revision_hash}` — so event-identity is anchored on more than a single mutable-bodied key. Until then a body pasted in via a *different* source_doc_id (snippet/Drive) is the known best-effort residual already documented under §15 Deletion & Retention.
- **The sync lock stays heartbeat-lease + local-deadline (Phase 2 hardening).** A two-runner clock-skew window (~lease/2) exists where both runners could briefly believe they hold the lock; the correct distributed fix is **fencing tokens** on every manifest write. That is not Phase 0 work for a single-user / local-first deployment with at most one optional scheduled runner. **Capture as a Phase 2 hardening item**; revisit only when operating multi-runner unattended sync.

---

### Residual risks (carried, tracked)

Known risks that survive Phase 0 by design. Listed so they are revisited at the right boundary rather than rediscovered as regressions.

1. **Live Phase-1 retirement hooks must not inherit the checkpoint-skip behavior unexamined.** The fact/conflict/action/vector/summary retirement hooks in `forget.py` (and `replacement.py`) are `run.has`-guarded and SKIP on resume — safe *only* while they are `na:no_store`. When a real store lands, a crash-window recapture + racing sync could re-create an artifact *after* the guarded hook checkpointed, and resume would not reclaim it. Before shipping any live hook, revisit the invariant documented at `twashta/forget.py:194`: each live hook must EITHER re-run on resume (drop the guard, require idempotency) OR rely on tombstone-last ordering + content tombstone to refuse recapture before the artifact can be created.
2. **Multi-runner hardening needs fencing tokens before this is a serious unattended multi-writer system.** The lock is acceptable for single-user / local-first + one optional scheduled runner (see the Phase 2 deferral above), but the clock-skew window is real; fencing tokens on every manifest write are the prerequisite for safe concurrent unattended writers.
3. **No live Drive integration harness exists.** Duplicate-folder traversal, divergence (strict manifest / lenient transcript), and erasure-spanning behavior are covered against an in-memory fake that overrides the six Drive leaf primitives (`tests/test_drive_kb.py`) — *not* against the live Google Drive API. The fake encodes our model of Drive's duplicate-name/duplicate-folder semantics and unspecified listing order; a behavior the live API exhibits but the fake doesn't would be uncaught. A real-Drive smoke harness is needed before relying on the Drive backend in production.

---

## 18. Repository & Configuration

### Repository

**`github.com/nilubhatt/twashta`** — personal GitHub.

> An agentic knowledge layer for your work. Self-compiling. Conflict-aware. Always-on.

Anyone can clone `twashta`, fill in their own `.env`, point it at their own Drive folder and vector store, and run their own agentic workers. No workspace-specific assumptions in the code — all org context, project names, and folder mappings come from `twashta.yaml` and `.env`.

### Configuration Design

All secrets and environment-specific values live in `.env` (gitignored). A committed `.env.example` documents every variable with inline comments so any new user knows exactly what to fill in.

Structural configuration (projects, source folders, templates) lives in `twashta.yaml` — the authoritative project registry. It contains no credentials, but project names, client names, and Drive folder IDs are **workspace metadata, not public information**: in a public repo they leak who your clients are and what you're working on. So the repo commits **`twashta.example.yaml`** (documented placeholder structure) and gitignores the real `twashta.yaml`, exactly like `.env.example`/`.env`. Your real registry is still versioned — it syncs to `twashta-kb/_manifest/twashta.yaml` in Drive, which has version history and is available to every machine you run twashta on.

**`.env.example`** (committed — fill in and rename to `.env`):
```bash
# ─── LLM Provider (per mode — presence-based rule) ─────────────────────────
# Options: claude_cli | anthropic_api | openai | codex
# claude_cli uses your local `claude` CLI (subscription, no token cost)
# INTERACTIVE = kb ask / draft / agent (you're at the keyboard)
# BATCH       = manual kb sync runs (you're present to see failures)
# SCHEDULED   = unattended runs via launchd/EC2 — API by default; kb schedule
#               enable refuses claude_cli here without an explicit override
LLM_PROVIDER_INTERACTIVE=claude_cli
LLM_PROVIDER_BATCH=claude_cli
LLM_PROVIDER_SCHEDULED=anthropic_api
LLM_MODEL_MAIN=claude-sonnet-4-6
LLM_MODEL_FAST=claude-haiku-4-5

# Required if any LLM_PROVIDER_* != claude_cli:
ANTHROPIC_API_KEY=
OPENAI_API_KEY=           # if either LLM_PROVIDER_* is openai or codex
OPENAI_BASE_URL=          # optional override (Azure, local Ollama, etc.)

# ─── Embeddings ────────────────────────────────────────────────────────────
# Options: voyage | openai
EMBEDDING_PROVIDER=voyage
EMBEDDING_MODEL=voyage-3-large
VOYAGE_API_KEY=
# OPENAI_API_KEY=         # reused above if EMBEDDING_PROVIDER=openai

# ─── Vector Store ──────────────────────────────────────────────────────────
# Options: pinecone | chromadb
VECTOR_STORE=pinecone
PINECONE_API_KEY=
PINECONE_INDEX_NAME=twashta

# If VECTOR_STORE=chromadb (local dev):
CHROMA_PERSIST_DIR=~/.twashta/chroma

# ─── Google Drive ──────────────────────────────────────────────────────────
GOOGLE_SERVICE_ACCOUNT_JSON=~/.twashta/drive-service-account.json
# Folder IDs are set per-project in twashta.yaml

# ─── AWS (MCP server hosting) ──────────────────────────────────────────────
AWS_REGION=us-east-1
AWS_APP_RUNNER_SERVICE_ARN=   # set after first deploy
TWASHTA_MCP_TOKEN=             # long random secret; server rejects requests without it
                              # (same variable referenced in .claude/settings.json headers)

# ─── Notifications ─────────────────────────────────────────────────────────
# Options: google_chat | slack | none
NOTIFICATION_PROVIDER=google_chat
GOOGLE_CHAT_WEBHOOK_URL=
SLACK_WEBHOOK_URL=            # if NOTIFICATION_PROVIDER=slack

# ─── Email / Chat Sources ──────────────────────────────────────────────────
# Microsoft Graph (Teams + Outlook) — set when org access is granted
MS_GRAPH_CLIENT_ID=
MS_GRAPH_CLIENT_SECRET=
MS_GRAPH_TENANT_ID=
MONITORED_EMAIL_DOMAINS=      # comma-separated: auditfirm.com,cloudflare.com
```

**`twashta.example.yaml`** (committed placeholder — copy to `twashta.yaml`, which is gitignored):
```yaml
workspace: my-twashta    # display name for this twashta instance

projects:
  - name: internal
    display: "Internal"
    parent: null
    drive_folder_id: TBD    # fill in: drive.google.com/drive/folders/{ID}
    raw_subfolder: _raw

  - name: client-a
    display: "Client A Engagement"
    parent: internal
    drive_folder_id: TBD

kb_store:
  drive_root_folder_id: TBD   # ID of the twashta-kb folder in Drive
  wiki_path: wiki
  manifest_path: _manifest
  actions_path: _actions

sync:
  date_confidence_threshold: MEDIUM   # LOW | MEDIUM | HIGH — min confidence to participate in conflict resolution
  auto_supersede_explicit_succession: true   # decision-grade sources stating a change may
                                             # auto-supersede (digest-visible, revertible)
  conflict_require_confirmation: true        # implicit/ambiguous collisions always HOLD
                                             # for human resolution — never auto-merged
  max_context_tokens: 60000
  max_staleness_hours: 48     # pending changes older than this escalate Chat nudges
                              # and flag kb_stale in every MCP retrieval response
  block_stale_drafts_hours: 72  # beyond this, stage_draft refuses high-stakes drafts
                                # (external recipient / client project) without allow_stale
  extraction_schema_version: 1  # bump on summarizer/normalizer prompt upgrades —
                                # re-extractions flow through divergence review
  review_expiry_days: 30        # untouched SPECULATIVE items flagged low_importance
                                # auto-expire (REVIEW_EXPIRED — recoverable); items
                                # touching risk/decisions/ownership/deadlines/commit-
                                # ments or linked to active work NEVER auto-expire

priority_weights:               # daily brief ranking (Section 2) — tunable
  urgency: 3.0
  external_commitment: 2.5
  exec_visibility: 2.0
  deadline_proximity: 2.0
  blocker_count: 1.5
  stale_duration: 1.0
  risk_severity: 2.0
  confidence_penalty: -2.0      # low-confidence inputs rank DOWN, never up

context_budgets:                # per-surface retrieval budgets, tokens (Section 2)
  brief: 12000
  triage: 30000
  investigation: 90000
  default: 60000                # kb ask / general retrieval
  default_action_horizon_days: 7   # due date for materialized ACTION facts
                                   # that specify no deadline
```

### Environments & CI/CD

**Three environments — dev / staging / prod — in one AWS account, namespaced `twashta-{env}-*`.** `TWASHTA_ENV` is the single switch (`twashta/environ.py`); every cloud resource name — DynamoDB tables, Pinecone index, ECR repo, App Runner service, Secrets Manager ids — derives from it, so the environments share an account without colliding and a deploy can't land in the wrong one by omission. The derivation is centralized so a later split to per-account isolation is mechanical.

**IaC: AWS CDK (Python), `infra/`.** One `TwashtaStack` parameterized by env. DynamoDB tables are generated from the runtime's own `table_specs()` — CDK and `ensure_tables()` share one definition, so schema cannot drift (asserted by `tests/test_infra_parity.py`). CDK owns staging/prod tables; `kb init` stays the dev convenience. The App Runner MCP service is gated behind a `deploy_app_runner` context flag (it's Phase 4 — provisioned only once its image exists); the ECR repo, secrets, tables, and least-privilege IAM role (RW on the seven tables, secrets read, CloudWatch write — design §14) provision now.

**CI/CD: GitHub Actions.**
- `ci.yml` (push/PR): ruff + pytest matrix on 3.12/3.13/3.14, actionlint, and `cdk synth` for all three envs (compile-checks infra, no AWS creds).
- `deploy.yml`: push to `main` → staging (auto); release tag `v*` → prod (gated by the `production` GitHub environment's required reviewers). Auth is **OIDC role assumption — no long-lived AWS keys**; the MCP image build is gated on `mcp/Dockerfile` existing (Phase 4).

---

## 19. Items Still Needed Before Phase 0

| Item | Owner | Notes |
|---|---|---|
| Google Drive root folder ID | Nilanjan | Get from URL when viewing folder in browser |
| Client engagement folder ID | Nilanjan | Placeholder in config for now |
| Google Chat space + webhook URL | Nilanjan | Create space "Twashta", enable webhook, copy URL |
| Monitored email domains | Nilanjan | For future MS Graph integration — e.g. auditor/vendor domains (email is Teams/Outlook, fed manually via `kb feed` until org grants API access) |
| Pinecone account | Nilanjan | Sign up at pinecone.io — free tier |
| Voyage AI API key | Nilanjan | Sign up at voyageai.com |
| AWS setup | Nilanjan | Uses existing `~/.aws/` credentials — DynamoDB tables (Phase 0), ECR repo + App Runner service (Phase 4) |
| AWS Secrets Manager | Nilanjan | Store Pinecone, Voyage AI, Drive service account keys, MCP bearer tokens |
| Project repo location | Nilanjan | `/Users/nil/work/code/twashta` (decided) |

---

## 20. Cost Estimates (Monthly)

| Service | Usage | Estimate |
|---|---|---|
| **Claude CLI** | Interactive + manual-sync LLM inference (runs on subscription) | **$0 — included in Claude subscription** |
| Anthropic API | Only if scheduled/unattended sync is enabled (`LLM_PROVIDER_SCHEDULED`) | ~$10–25/mo at nightly cadence; $0 while sync stays manual |
| Voyage AI | ~5k docs × 1k tokens avg for embeddings | ~$5–10/mo |
| Pinecone | Serverless, ~50k vectors | Free tier (1M vectors free) |
| AWS App Runner | MCP server (always-warm; idle instance bills for provisioned memory) | ~$5–10/mo |
| AWS DynamoDB | Operational state (actions, conflicts, events, sync flags), on-demand | <$1/mo |
| AWS Secrets Manager | API keys stored securely | ~$1/mo |
| Google Drive API | Read/write ops | Free (within quota) |
| **Total** | | **~$11–21/mo manual-sync mode; ~$21–46/mo with scheduled sync enabled** |

---

*Document generated from design session — 2026-06-11*  
*Plan file: `/Users/nil/.claude/plans/i-want-to-build-idempotent-lecun.md`*
