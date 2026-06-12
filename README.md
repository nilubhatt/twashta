# Twashta

**Source-grounded executive operating and investigation system.**

Twashta (Sanskrit: त्वष्टृ, *Tvaṣṭṛ*) is the artisan god of the Vedas — the heavenly
builder who forges the instruments the other gods wield. This is one person's own
little factory: raw work history in (meeting transcripts, documents, pasted emails),
finished work out (daily briefs, investigations with source files, staged drafts,
tracked follow-ups). *(Claude-session capture is on the roadmap — see the build
status below for what's wired today.)*

> Ask what needs your attention, and Twashta gives you the answer with context,
> drafts, and next actions ready.

## The daily loop

```bash
kb sync                         # ingest new Drive/Fathom/snippet data
kb today                        # daily priorities, ranked
kb missed --since yesterday     # what changed / what slipped
kb followups                    # who I owe, who owes me
kb investigate "<issue>"        # reconstruct an issue with files + evidence
kb draft "<message goal>"       # stage a draft — never auto-sent
kb review                       # resolve conflicts / uncertain facts
```

The governing design principle: **make you look prepared without making the system
overconfident.** Every claim is provenance-tracked; conflicting facts are held for
human resolution, never silently merged; uncertainty is phrased, not hidden.

## Setup

```bash
pip install -e .
cp .env.example .env                      # fill in keys
cp twashta.example.yaml twashta.yaml      # define your workspace + projects
kb init                                   # DynamoDB tables + Pinecone index, validates config
kb sync --project work                    # first ingestion (idempotent — rerun freely)
```

Current build status: `kb sync` runs the full ingestion pipeline (Drive folders,
pasted snippets via `kb feed`, Fathom transcripts via `kb fathom pull`) with
chronological ordering, idempotency, and event emission. `kb forget --source`
implements the right-to-forget cascade (chunk + raw-intake deletion, manifest +
content tombstones, pending cleanup, `DOC_FORGOTTEN`); `kb repair-manifest` and
`kb purge-ack` cover Drive-backend recovery (divergent-manifest reconcile, manual
revision-purge acknowledgement). Fact extraction and the
executive loop commands (`kb today`, `kb missed`, `kb investigate`, …) land next
per the build order in [docs/design.md §17](docs/design.md); they are visible as
stubs that name their build-order row.

Bring your own: Google Drive service account, AWS account (DynamoDB + App Runner),
Pinecone (free tier), Voyage AI key, and either a Claude subscription (`claude` CLI)
or an Anthropic API key.

The full system design lives in [docs/design.md](docs/design.md).

## License

Apache-2.0
