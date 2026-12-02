# Execution Cost and Price-Basis Contract

Status: **Implemented in Paper and Backtest as an opt-in versioned model; not provider-certified and disabled by default.**

The engine does not infer a broker, spread, commission, slippage, swap schedule, or OHLC price basis. The module engine/mas/execution_costs.py provides an immutable, explicit configuration contract. Both run_paper and backtest_mas accept execution_cost_model and persist the exact model snapshot on every opened position. Existing positions continue using their original snapshot at settlement; changing a later run's model does not rewrite their costs.

## Configuration

Pass an execution_cost_model mapping to Paper or Backtest:

- version: immutable model identifier.
- price_basis: BID, ASK, or MID. LAST and unknown bases are rejected.
- spread_pips: full spread in pips (not half spread).
- commission_per_lot_per_side_usd: USD per lot per side; the model applies the same explicit rate to entry and exit, so round-turn cost is twice this value times lots.
- slippage_pips_per_side: adverse slippage charged symmetrically on entry and exit in pips. It is recorded as a separate monetary cost and is not also embedded in fill prices.
- swap_buy_per_lot_per_rollover_usd and swap_sell_per_lot_per_rollover_usd: separate signed USD amounts per lot per explicitly supplied rollover instant. Negative values are credits.
- rollover_timestamps_utc: explicit timezone-aware ISO-8601 timestamps. No weekday or triple-swap convention is inferred.
- account_currency: currently USD only.

Every zero is an explicit user-provided assumption. Missing values are errors, never silently replaced with zero.

## Price-side rules

BUY entry uses Ask and BUY exit uses Bid. SELL entry uses Bid and SELL exit uses Ask. MID bars are shifted by half the full spread; BID/ASK bars are shifted by the full spread only when the required side is opposite. The same side transform is applied to exit OHLC and SL/TP, so spread is not charged twice.

## Current support boundary

- The calculation core supports quote currencies already denominated in USD (EURUSD, GBPUSD, AUDUSD, XAUUSD under the repository current instrument metadata).
- Non-USD quote currencies fail closed until an independent, timestamped quote-to-USD conversion source exists. The existing exit-price proxy is not treated as certified.
- Explicit rollover timestamps are required. No weekend, holiday, or triple-rollover rule is assumed.
- A configured model is labeled CONFIGURED_UNCERTIFIED_PROVIDER: explicit user inputs do not certify that CSV data really has the declared price basis or that costs match a broker.
- Default behavior remains the existing gross-only legacy simulation. Close events are explicitly labeled LEGACY_GROSS_ONLY_UNCERTIFIED; such results are not net-of-cost or broker-realistic.
- When configured, Paper and Backtest use the same entry-side conversion, exit-side OHLC transformation, commission, slippage, and explicit rollover schedule. Net settlement and risk-loss accounting subtract the recorded costs exactly once.

## Accounting

The ledger continues to store gross PnL and separately records commission, slippage, and signed swap. Net PnL is gross minus commission minus slippage minus swap. Spread is reflected once in the executable entry and exit prices, not subtracted again as a monetary fee. The complete immutable model snapshot is stored on the opening event and position projection. The close event records the exact model version, quote basis, spread metadata, rollover count, and realized monetary cost breakdown for deterministic replay.

## Validation gates still required

1. Confirm provider/file price basis from source documentation or independently observed synchronized quotes.
2. Supply instrument-specific lot, tick, pip, contract, and conversion metadata with version hashes.
3. Validate fills against quote/tick history, including gaps and stop/target collisions.
4. Validate commission schedule and rollover timestamps against authoritative account terms.
5. Run deterministic Paper/Backtest parity fixtures using identical data and model snapshots, including a changed configuration between entry and exit to prove the open position retains its original model.
6. Keep results labeled uncertified until all provider and historical validation gates pass.
