# privacydesk — reading-room, privacy-budgeted visitor statistics

A small exercise implementation of a privacy budget behind a reading-room
display board.  The perturbation in `privacydesk/core.py` is a **deliberately
toy, deterministic mechanism**.  Nothing here estimates privacy strength from
random samples, and no perturbation algorithm is invented beyond a mock; the
point of the exercise is the *accounting* and the *presentation rules*.

## The pieces

| Module | Role |
| --- | --- |
| `core.py` | Household unit, per-household `Budget`, mock `Mechanism`, `ReleaseRecord` (true total stays here, only `public_value` leaves), `Exhibit` (public-only board input). |
| `ledger.py` | Persistent spend keyed by **query/release**, not by request. Sign reserves, ack commits, a lost ack rolls back. |
| `query_desk.py` | `ask_detailed` (direct route) and `ask_table` (published-table route); `ack` / `retry`; `deliver_exhibit`. |
| `board.py` | Read-only `DisplayBoard`, `PublicationIndex` (metadata-only release→period stamp), trend statement with independence. |
| `catalog.py` | The "ordinary entrance": registers new synthetic check-in batches, which are then queried like anything else. |
| `handover.py` | The 客流周刊停刊交接 layer: claimable-column manifest from admitted table slices, venue license/quota audits, 刊号-keyed migration to real venue numbers, idempotent first draft, and adjudication of unconfirmed sold orders. |
| `handover_demo.py` | Narrative walkthrough of the whole handover, including the coverage change and license revocation mutations. |

## What the rules guarantee

- **Charge per affected household, once per release.** A household in two
  slots of one query is charged once for that release; two releases charge it
  twice. Caps follow the household, never the slot number.
- **Exact re-send costs nothing.** The ledger is keyed by release; publishing
  the same release again returns the recorded figure and spends nothing.
- **Never re-roll on retry.** The figure is *born once*. A lost acknowledgment
  is rolled back (zero real spend), and an honest retry with the same key
  reuses the same perturbation and figure.
- **A hot household runs out first.** A new base release touching an exhausted
  household raises `BudgetExceeded`; nothing is reserved, and already
  published releases can still be re-sent.
- **Direct route** keeps a genuine fresh release per new question (so a
  follow-up about a sub-range costs budget again). **Published-table route**
  publishes one agreed range up front; later slices are composed from stored
  cells — no extra spend — but cannot show a dimension the table never had.
- **Board shows only received exhibits**, rebuildable from public numbers.
  An exhibit whose publication belongs to another period cannot be hung as the
  current period, even if relabeled (checked via `PublicationIndex`).
- **Independence is about perturbation evidence, not overlap.** Two views of
  one publication (or any pair sharing a fingerprint/lineage) are **one**
  observation and cannot be signed as "two independent observations". Two
  genuinely separate paid releases are two observations; when both show a
  rise the statement signs as a rising trend.

## Run

```bash
python3 -m unittest discover -s tests -v   # 33 tests
python3 demo.py                            # narrative walkthrough
python3 handover_demo.py                   # 客流周刊停刊交接 walkthrough
```

## The cessation handover (`handover.py`)

The weekly that stops publishing hands its booked columns to one of two partner
venues.  The layer reuses the engine above instead of inventing parallel
mechanics:

- **Claimable list from real capabilities.** `SupplyOffice.build_manifest`
  reads only ledger-admitted tables (`QueryDesk.existing_table`) and probes
  every booked slice with `PublishedTable.compose`.  A slice the table never
  published is collected as rejected via the existing `TableDoesNotSupport` —
  the same out-of-range refusal the base suite checks.  Every claimable slice
  carries the base release id/fingerprint, so a column can *follow* on the same
  publication and the material is never generated twice or charged again.
- **Intake only against the handover piece.** `IntakeDesk` migrates an order
  only from a sealed `HandoverPackage` (application + manifest + the few
  locked columns).  Per order it audits the continuous sold-issue sequence,
  the venue's home/cross-region license (a revoked 跨区许可 blocks exactly that
  region), and the venue's distinct-column quota (checked as a whole, so a
  refused order never half-consumes a slot).
- **Real numbers, 刊号-keyed records.** Each migrated order lands in the
  destination venue's own registry (`JIA-LINE-8801#KH-1001` …).
  `RetirementLine` keeps `TransitionRegistry` records keyed by subscriber 刊号
  at the retired old number `KLZ-WEEKLY-01`; subscribers query the actual
  arrangement there (`line.lookup(刊号)`).  Migration is idempotent per 刊号
  and the handover-day first draft is recorded once, by the destination
  venue's authorised actor; a wrong actor (old-line editor or another venue)
  raises `NotAuthorized` and leaves no draft.
- **No sold issue is silently cut.** Every `SoldIssue` ends in one terminal
  state: `venue_handover`, `old_line_reprise` (same-publication re-fetch at
  the old endpoint), or `credit_note` (a sold slice with no published cell).
- **Chosen route — freeze-and-lock (Plan A).** The old line freezes at
  `2026-12-07T12:00`; two manifest-backed columns are locked for the stable
  afternoon run; the six pre-noon confirmations migrate in one deterministic
  pass.  The three subscribers still unconfirmed are *not* auto-assigned:
  `adjudicate_reprise_and_credit` handles already-published slices plus credit
  for gaps, and `adjudicate_assign` runs the full audit for a recorded later
  confirmation (the controlled substitute for the brief dual-station window).

The mandated verification sequence lives in `tests/test_handover.py`: a
worktree at the base commit was used first to verify only the existing
out-of-range slice rejection (`git worktree add --detach /tmp/handover-slice-check
3609d54`; `tests.test_board.TwoRouteTests.test_published_table_cannot_show_unsupported_dimension`),
then the handover suite starts from the actually claimable republished columns,
changes one upstream coverage item (W49-east withdrawn → revised `tbl-flow-region-v2`),
and separately revokes JIA's `XREG-JIA-E` cross-region permit.  Every phase
reads migration records by 刊号 and asserts the handover-day first draft was
actually completed by the authorised side.

## Tests by requirement

- `tests/test_signing.py` — per-household charging, idempotent re-send,
  lost-ack refund + same-figure retry, hot-household exhaustion.
- `tests/test_board.py` — period rejection, relabel refusal, shared-evidence
  single observation, two real releases = two observations, both routes.
- `tests/test_scenarios.py` — both query orders reconcile to the same real
  spend; lost-ack retry spends once; period rollover; rising pair signed;
  shared-evidence pair refused; new batch through the ordinary entrance.
- `tests/test_handover.py` — worktree-baseline slice rejection; manifest from
  claimable columns only; coverage-change recheck; single cross-license
  revocation isolation; 刊号-keyed migration to real venue numbers; quota audit;
  authorised/idempotent first draft; adjudication of all unconfirmed sold
  obligations with every issue accounted.
