# Paper / Backtest Lifecycle Parity Matrix

Status: **Audit record — partial parity only**

This matrix describes the currently inspected implementation. It is not a claim of complete engine equivalence.

## Shared behavior verified in source

- Paper imports and calls the same `_advance_position` implementation used by Backtest.
- With the legacy path, both use the same modeled entry convention: candle close plus/minus the configured typical spread. With an explicit execution-cost model, both use the same BID/ASK/MID conversion contract and immutable per-position model snapshot.
- Both reauthorize sizing through the Risk Agent at the modeled fill price.
- Both settle full positions through the shared SQLite Ledger event contract.
- In the default legacy path, commission, slippage, and swap are zero placeholders and the result is explicitly uncertified. An opt-in versioned execution-cost model records explicit commission, slippage, and rollover swap in both engines; provider price-basis and cost certification remain outstanding.
- The stop/target OHLC resolver prioritizes stop loss when both SL and TP are touched in the same candle and models a stop gap at the worse candle-open price.

## Lifecycle matrix

| Lifecycle path | Paper | Backtest | Evidence / status |
|---|---|---|---|
| Full TP close | Supported | Supported | Deterministic integration parity test exists |
| Full SL close | Supported | Supported | Deterministic integration parity test exists, including risk-state projection comparison |
| Same-candle SL/TP collision | Shared resolver | Shared resolver | Resolver is common; dedicated parity coverage should remain explicit |
| Stop gap | Shared resolver | Shared resolver | BUY/SELL gap tests exist; configured model transforms OHLC to the exit side, but source CSV price basis still requires provider verification |
| Open position at end of current data batch | Remains open | Not applicable during ordinary steps | Paper dataset-boundary test exists |
| Backtest end-of-dataset settlement | Not performed by Paper | Forced `TIME_EXIT` | Intentional semantic difference; dataset exhaustion is not a Paper execution event |
| Partial close / scale-out | No engine path identified | No engine path identified | Ledger can replay partial-close events, but engine settlement loops inspected here emit full `PositionClosed` events |
| Commission / slippage / swap | Explicit when configured; otherwise legacy zero placeholders | Same contract as Paper | Opt-in model implemented; default remains gross-only and uncertified; see `EXECUTION_COST_CONTRACT.md` |
| Intrabar Bid/Ask reconstruction | Not established | Not established | Input schema does not preserve price basis or synchronized quotes |
| Cross-pair FX conversion freshness | Not certified | Not certified | Conversion provenance and maximum quote age remain open |

## Important semantic boundary

Paper and Backtest should not be forced into identical behavior at dataset exhaustion. A finite historical sample ending is a backtest boundary condition; it is not proof that a Paper position was closed by the market. Paper therefore leaves an untriggered position open. Backtest may report a separately labeled `TIME_EXIT` for sample accounting, but those results must not be confused with a strategy-generated SL/TP close.

## Partial-close design gate

The Ledger's `PositionPartiallyClosed` replay support is not sufficient to claim engine support. Before implementing scale-outs, define and test:
- which target(s) trigger a partial fill and what fraction of original lots is closed;
- whether remaining stop loss moves, and exactly when;
- whether risk exposure and reserved risk are recalculated after each partial fill;
- how commission, swap, slippage, and conversion are allocated across partial fills;
- how trade-level consecutive-loss state is determined (only after final close);
- idempotency and crash recovery between partial fills and final close;
- identical event generation for Paper and Backtest under the same deterministic market input.

No partial-close behavior should be invented or enabled until these strategy semantics are explicitly specified and covered by deterministic tests.

## Acceptance criteria for full parity

1. Same immutable market input, strategy configuration, symbol specification, and initial account state.
2. Same signal/fill decisions at every eligible decision timestamp.
3. Same ordered lifecycle events and canonical payload fields for all non-boundary paths.
4. Same gross/net PnL, equity, open positions, risk state, and loss streak after replay.
5. Explicitly classified differences for dataset boundary, unavailable data, and unsupported execution-cost inputs.
6. Deterministic tests for TP, SL, gaps, same-bar collisions, partial exits (once specified), retries, and crash recovery.

## Scope and safety

This document changes no runtime behavior, strategy rules, or risk settings. It does not authorize broker connections, Live execution, or trades. PR #50 is the prerequisite ledger/risk implementation and PR #68 carries the temporal-integrity and execution-cost work; both remain subject to exact-head CI, independent review, and the repository's merge policy.

## TP1 / TP2 execution semantics audit

Source inspection on the feature branch confirms the following current contract:

- The technical agent derives TP1 at 1.5R and TP2 at 2.2R from the candidate entry and stop distance.
- The signal response exposes both target prices, but the aggregator authorizes risk against TP2.
- Backtest position state persists TP2 as its active target; the shared `_advance_position` resolver tests only SL and TP2.
- Paper's settlement path uses that same resolver. The Ledger's `PositionPartiallyClosed` replay support is exercised by Ledger unit tests, but neither Paper nor Backtest settlement loop inspected here emits that event.
- The Paper open-position projection/event contract retains TP2, not a durable TP1 execution instruction. Therefore TP1 is currently an informational signal level, not an executable scale-out trigger.

This is an implementation fact, not a recommendation that TP1 should be ignored by all strategies. Enabling TP1 scale-out requires a separately approved strategy contract defining the fraction, fill-price model, remaining-position stop policy, risk reservation, cost allocation, and final-close loss-streak semantics. Until then, do not report TP1 as a realized partial exit or count it as an executed trade-management action.

## Shared Risk Agent defaults

The Paper and Backtest engines both use the same Risk Agent authorization at the signal and modeled-fill stages. The current approved defaults on this branch are:

- Maximum requested risk per trade: **0.5% of current equity**.
- Maximum daily loss budget: **2.0%**.
- Maximum concurrent open risk: **3.0%** (unchanged).
- Maximum weekly loss budget: **6.0%** (unchanged).

For a USD 10,000 account, a full-size authorization therefore requests USD 50 risk before conservative lot-step rounding. A daily loss state of 1.6% plus a new 0.5% risk request must be rejected by the 2.0% daily budget. These are code-level defaults, not broker guarantees; any future configuration override must be immutable and included in the risk configuration fingerprint.
