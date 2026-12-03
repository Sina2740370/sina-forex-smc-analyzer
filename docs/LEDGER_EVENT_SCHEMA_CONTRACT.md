# Ledger Event Schema Contract — PositionOpened / Sizing Authorization

Status: **Implemented runtime contract and engineering record on the ledger-hardening branch.** Schema-v2 PositionOpened validation, transactional lifecycle checks, Risk Agent reauthorization in Paper/Backtest producers, and replay validation are implemented. This is not a claim of broker/provider certification or authenticated human approval.

## Scope

Define a backward-compatible validation boundary between the Risk Agent's immutable `SizingResult`, the `PositionOpened` event written by Paper/Backtest, and the open-position projection reconstructed by SQLite Ledger.

The ledger is the accounting source of truth. A sizing snapshot is an authorization record, not merely display metadata. It must remain attributable to the exact position that was opened.

## Verified current behavior

- `engine/mas/paper.py` and `engine/mas/backtest.py` persist an approved `SizingResult`, risk context, equity snapshot, and optional execution-cost snapshot in each new schema-v2 opening event.
- `SQLiteLedger` validates the event registry, schema allowlist, identity, decimal risk arithmetic, lot constraints, and complete position lifecycle at append and replay boundaries.
- Production Paper/Backtest opening writes pass an atomic Risk Agent validator while the SQLite `BEGIN IMMEDIATE` transaction is held; it reconstructs the authoritative account prefix and reauthorizes the proposed opening.
- Schema-v1 historical events remain replayable under the legacy compatibility policy. New schema-v2 openings without auditable risk reservations fail closed.

## Compatibility strategy

1. Preserve schema-version-1 replay compatibility for historical events and classify absent sizing authorization as legacy/unverified.
2. Require complete, approved sizing snapshots for schema-v2 `PositionOpened` events. Missing authorization fields are never synthesized.
3. Validate event identity, risk arithmetic, lot constraints, lifecycle transitions, and replay invariants at append time and during projection rebuild.
4. Reauthorize Paper/Backtest openings against the transaction's authoritative prior-event snapshot before commit.
5. Do not rewrite existing append-only events. Migrations remain additive and preserve original event identity, payload, and idempotency semantics.

## Required invariants for a versioned sizing snapshot

All financial quantities remain canonical decimal strings; parsing and comparisons use `Decimal`, never binary float.

- Required identity: `sizing_id`, `approved`, `symbol`, `direction`, `spec_version`, `risk_config_hash`.
- Authorization: `approved` must be exactly true; symbol and direction must equal the enclosing `PositionOpened` fields.
- Quantity/price binding: snapshot `lots`, `entry_price`, and `stop_loss` must equal the enclosing position's lots, entry price, and stop-loss fields after canonical Decimal normalization.
- Positive finite values: lots, entry price, stop loss, requested risk, actual risk, per-lot risk, lot step, minimum lot, and maximum lot must be finite and positive.
- Risk arithmetic: `actual_risk == per_lot_risk * lots` under the sizing precision contract; `actual_risk <= requested_risk` because sizing rounds down conservatively.
- Lot constraints: lots must be within min/max bounds and aligned to lot_step. Define the precision/quantization rule explicitly before enforcement; do not use a float tolerance.
- Directional stop: BUY requires stop_loss below entry_price; SELL requires stop_loss above entry_price.
- Fingerprints: `spec_version` and `risk_config_hash` must be non-empty. Their source payloads should be retained or deterministically reconstructable if later audits need to reproduce the hash.
- Unknown fields: preserve them for forward compatibility only if the event schema version explicitly allows them; reject unknown required-version changes rather than silently interpreting them.

## FX metadata boundary

Current implementation records the caller's supplied `price` as `fx_rate` for non-USD quote symbols. The timestamp is also caller supplied; neither value proves an independently sourced, fresh conversion quote.

Do not promote these fields to a certified FX quote. A future FX quote contract must identify:
- base currency and quote currency;
- pair and conversion direction;
- rate and source/provider identity;
- observed timestamp and timezone normalization;
- maximum permitted age and stale/missing-data policy;
- whether the rate is entry-time sizing conversion or exit-time realized-PnL conversion.

Do not add a freshness rejection gate until the source and policy are defined and tested against supported symbols.

## Implemented regression coverage and remaining certification

- Valid Paper and Backtest snapshots pass and survive close/reopen/replay unchanged.
- Missing snapshot remains accepted only for the explicitly supported legacy event version.
- New-version event with missing, unapproved, malformed, non-finite, zero, or negative snapshot fields is rejected.
- Mismatched symbol, direction, lots, entry price, or stop-loss is rejected.
- Decimal arithmetic mismatch, over-request risk, invalid lot-step alignment, and out-of-bounds lots are rejected.
- Idempotent retry with byte-equivalent canonical payload is accepted; reuse of the same key with a changed snapshot is a conflict.
- Replay fails closed on an invalid new-version snapshot and remains deterministic across restart.
- Existing Paper/Backtest parity, ledger rollback, append-only, crash-recovery, and risk-boundary suites remain green on Python 3.11 and 3.13.

## Non-goals and safety

- No broker, Live execution, order routing, or network quote retrieval.
- No automatic FX-rate inference or synthetic conversion metadata.
- No change to risk percentages, strategy logic, TP1/TP2 behavior, spread, commission, slippage, or swap.
- No main-branch change and no merge as part of this design record.

## Exit criteria

The branch has implementation and regression coverage for the versioned contract, legacy policy, append/replay validators, transactional Risk Agent reauthorization, concurrency reservation, migration recovery, and cost settlement. Exact-head CI is required after every subsequent commit. Independent review, provider-data validation, and all other PR #50 / PR #68 acceptance gates remain mandatory.

## Version-2 PositionOpened identity and validation order

A schema-version-2 `PositionOpened` event must carry a non-empty event-level `trade_id`. The Risk Agent sizing snapshot must agree exactly with the immutable position payload for symbol, direction, lots, entry price, and stop loss before the ledger accepts the event. After identity consistency is established, the ledger validates risk arithmetic, lot bounds and step alignment, and directional stop placement. Negative tests that target a later invariant must keep the corresponding outer position fields aligned with the snapshot so they exercise that invariant rather than failing the earlier identity check.

## Runtime event registry and schema allowlist

The runtime now maintains an explicit event registry in `engine/mas/ledger.py`.
Projection-affecting event types are enumerated separately from stored-only
event types (`FillRecorded` and `AuditMarker`). Stored-only events are retained
in the immutable log but intentionally do not mutate the account projection.

Append validation rejects event types outside the registry. It also rejects
non-integer schema versions, versions outside the event-specific allowlist,
and schema version 2 on event types other than `PositionOpened` and
`RiskLockReleased`. `RiskLockReleased` v2 requires non-empty reviewer, reason,
and approval-reference metadata; new v1 releases are rejected while historical
v1 records remain replayable. Replay repeats the registry, version, and v2
release-metadata checks so unsupported persisted records fail closed.

The initial registry-only change deliberately left lifecycle, identity, and
migration recovery as separate acceptance gates. Those gates are now addressed
in the following implementation sections; each remains subject to CI and
integration validation on the final branch head.


## Lifetime trade identity and settlement cost invariants

Implemented on the ledger hardening branch:
- A `PositionOpened` event must carry a non-empty `trade_id`; the value is normalized into the immutable event envelope.
- An account may use a given `trade_id` for only one opening event over its entire event history. Closing a position does not make that identifier reusable.
- The append transaction checks persisted openings and earlier openings in the same batch. Idempotent retries of the original opening event remain valid because the idempotency match is resolved first.
- Replay independently rejects a repeated `trade_id`, including reuse after a prior position was fully closed.
- Commission and slippage must be finite decimal strings greater than or equal to zero. Swap must be finite but may be positive or negative because rollover credits and debits are both possible.
- These checks apply at append and replay boundaries. They do not introduce assumed costs or change Paper/Backtest producer values.

Validation status: regression tests cover lifetime identity, same-batch rollback, idempotent retry, persisted-history rejection, negative/non-finite commission and slippage, and signed swap. Exact-head CI must be checked against the current branch head; earlier successful runs do not certify later commits.


## Pre-commit position lifecycle validation

The append transaction now validates the complete ordered position lifecycle for every affected account after inserting the candidate batch but before committing:
- Position openings require a unique lifetime trade identity, finite positive lots, and a finite positive entry price.
- Marks and close events must reference a currently active position.
- Close quantities must be positive and cannot exceed the remaining quantity.
- A full close must settle exactly the remaining quantity; a partial close must leave a positive remainder.
- Gross PnL and settlement costs must be finite decimal strings; commission and slippage must be non-negative while swap remains signed.
- The validation runs against the transaction's own database view under `BEGIN IMMEDIATE`. If any event fails, the entire batch is rolled back.
- Idempotent retries are resolved against their original stored event before lifecycle validation, preserving retry behavior without applying the event twice.

The same lifecycle rules remain independently enforced during replay. This is defense in depth: invalid history cannot be newly committed through the supported append API, and persisted corruption is still rejected during projection rebuild.


## Crash-safe legacy Paper migration

The Paper importer now uses immutable migration intent/completion metadata:
- A pending marker is written before importing legacy state or journal records.
- Seed events are appended as one atomic batch using deterministic legacy idempotency keys.
- The immutable initial-balance baseline is written only after the seed batch is durable.
- A completed marker is written last. On restart, a pending but incomplete migration re-reads the legacy source and retries the same event batch; idempotency prevents duplicate import.
- The importer recognizes the former implementation's metadata-only crash window (initial balance present, no ledger events, no migration completion marker) and completes the import from the still-authoritative legacy state/journal.
- An account with existing non-migration events, no baseline, and no pending migration still fails closed rather than guessing its opening balance.

Crash-injection tests cover interruption before baseline persistence, interruption before the completion marker, and recovery of the older metadata-only failure state.


## Version-2 RiskLockReleased audit contract

New `RiskLockReleased` appends now require schema version 2 and non-empty
`reviewed_by`, `reason`, and `approval_reference` fields. Historical
schema-version-1 release events remain replayable for backward compatibility,
but new v1 releases are rejected. The Paper release API requires an explicit
approval reference and writes the same immutable metadata on the event.

Important security boundary: these fields provide audit attribution only.
They do not authenticate the reviewer, prove that an approval ticket exists,
or establish separation of duties. No identity provider or authorization
service is currently integrated; the release operation must not be described
as authenticated approval. A future authenticated workflow must verify the
actor and approval reference against a trusted authorization system before
appending the event.


## Version-2 CashAdjustment provenance

New `CashAdjustment` appends require schema version 2, a finite non-zero
decimal-string `amount`, and non-empty `actor`, `reason`,
`approval_reference`, and `source` fields. Historical v1 adjustments
remain replayable, but new v1 adjustments are rejected. The repository currently
has no Paper/Backtest or API cash-adjustment producer; callers must not fabricate
a provenance record or treat these metadata strings as independently
authenticated identity/approval. A future administrative workflow must validate
the actor and approval reference against a trusted authorization system.
