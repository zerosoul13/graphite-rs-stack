# QA engineering — canonical map pointer

The canonical QA map for the Graphite modernization lives in the Brownfield
**Obsidian vault**, not in this file. This file is a pointer, not a copy:
**Obsidian is the canonical internal map; GitHub is the public work product.**

## Documentation convention

- **Obsidian vault** is the canonical internal QA map: the defect log, severities
  (S1–S4), required evidence, lifecycle, and engineering field notes.
- **GitHub** is the public work product: the drop-in contract, the VDC scorecard,
  the proof wall, and the gate docs. It does not duplicate the vault's working map.
- **Done-state includes "vault note updated".** A QA task is done only when its
  vault note carries current status, links, and results. The automation updates
  the vault, not this file.

## Canonical locations (vault)

- `Defects/README.md` — defect conventions, severity (S1–S4), evidence, lifecycle.
- `Defects/Defect log.md` — open/closed defect tables and counts.
- `Defects/DEF-*` — one note per defect.
- `Engineering Docs/` — engineering field notes (summary / TL;DR / numbers / learned / open / links).
- `Product/Proof and status vocabulary.md` — proof-status vocabulary.

GitHub remains the source of truth for the **drop-in contract**
(`docs/contract/drop-in.md`), the **VDC scorecard** (carbon-relay-rs
`docs/scorecard/scorecard.md`), and the README proof wall; the vault links to
these rather than copying them.

## Sources of truth and defect conventions

**Sources of truth, in precedence order when they disagree:**

1. The pinned oracles: `carbon-relay-ng` v1.5.22 (`e1c18be`), `go-carbon` v0.19.1 (`9a857e8`), Graphite-web 1.1.10 (`6d5d845`), graphite-api 1.1.3 (`00a0e5b`), Whisper 1.1.10 (`51f798f`).
2. The drop-in contract (`docs/contract/drop-in.md`, current version `0.4.0`) and its executable conformance signals in `signals/`.
3. Component README compatibility matrices and `docs/proof-status.md` tables, checked by the proof-freshness gate.
4. The generated VDC scorecard (`carbon-relay-rs/docs/scorecard/scorecard.md`).

**Defect conventions** follow the vault guide `Defects/README.md`: a defect is reproducible behavior contradicting the contract, a README claim, or the pinned oracle. Severity is S1 (critical: data loss, silent wrong results, false green hiding an outage), S2 (high: core path broken or common config/parity divergence), S3 (medium: edge case or workaround exists), S4 (low: docs/cosmetic/rare edge). Each defect carries exact commands, environment/commit, expected vs actual, oracle evidence, and component scope.

## Ownership

- **QA Engineer** owns "does it still work": automation, test-suite audits, and
  triage, plus the vault's canonical QA map.
- **Founder** owns "does it match the vision": release and roadmap.

The vault stays the canonical QA map and the automation updates it.

---

The previous full text of this document has moved to the vault; this file no
longer duplicates it.
