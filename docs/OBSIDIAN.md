# Obsidian as the human-readable memory

The vault is where AIOS writes things for you to read, and where you keep things for AIOS to read. Raw
transcripts never go there; only distilled notes, each linking back to its source by id.

## Suggested layout

```
Vault/
  00-Inbox/
    Capture/            one note per day: YYYY-MM-DD.md, plus summaries         (written by ear-worker)
    Calls/<Contact>/    one note per call: YYYY-MM-DD_HHMM.md                    (written by ear-worker)
    Drafts/             weekly SOP candidates, book seeds, post drafts           (written by ear-drafts)
  10-Daily/             your daily notes; ear-daily appends the debrief
  20-Content/           drafts you approved and moved here yourself
  95-AIOS/
    agents/             point AIOS_AGENTS_DIR here to edit agents inside Obsidian
    ear/glossary.yaml   names and terms the transcriber keeps mishearing
```

Nothing moves out of `00-Inbox` until you move it. Draft notes carry frontmatter like
`destination: 20-Content/` so you know where each one is meant to go.

## Frontmatter written by AIOS

Call notes (`00-Inbox/Calls/<Contact>/YYYY-MM-DD_HHMM.md`):

```yaml
---
type: call-summary
source: aios-ear
capture_id: 20260302-093012-a1b2c3d4   # links to the raw transcript in the encrypted store
contact: Maya
direction: incoming
date: 2026-03-02
time: "09:30"
duration_min: 12.5
category: company-admin                # from ear.yaml taxonomy
people: [Maya]
topics: [timetable, mentors]
tags: [aios-ear, call]
---
```

Day notes (`00-Inbox/Capture/YYYY-MM-DD.md`) carry `type: capture-day`, `chunks` and `minutes_in_conversation`.
Each note ends with a pointer like `capture:<id>` to its raw transcript, which stays local.

Use Dataview to build dashboards, for example the longest calls this month:

```dataview
TABLE contact, duration_min, category FROM "00-Inbox/Calls" WHERE type = "call-summary" SORT duration_min DESC LIMIT 20
```

## Agents in the vault

Set `AIOS_AGENTS_DIR=/path/to/Vault/95-AIOS/agents` and copy `agents/definitions/*` there. Each agent becomes a
folder of Markdown you can edit on any device, with backlinks, search and history. `memory.md` grows as agents
call `remember`; prune it during your weekly review.

## Privacy checklist

- Keep the vault on the encrypted volume or with FileVault on.
- Exclude `00-Inbox/Calls` from any cloud sync you do not control.
- The ear MCP server never returns raw transcripts unless `mcp.allow_transcripts: true`, and its agent scope drops
  personal, family, health and finance categories entirely.
