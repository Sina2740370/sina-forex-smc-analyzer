# MAS Contract Engine

## Purpose

The contract engine is the single source of truth for instrument contract arithmetic:
base/quote currency, contract size, tick size/value, pip size/value, lot constraints,
display precision, and typical spread assumptions.

It is used by the legacy `engine.mas.symbols` facade so existing Paper, Backtest,
and risk-agent callers retain their public interface while sharing one profile source.

## Explicit simulation assumptions

| Symbol | Contract size | Quote | Pip size | Pip value / lot | Tick size | Tick value / lot |
|---|---:|---|---:|---:|---:|---:|
| EURUSD | 100,000 | USD | 0.0001 | 10 USD | 0.00001 | 1 USD |
| GBPUSD | 100,000 | USD | 0.0001 | 10 USD | 0.00001 | 1 USD |
| AUDUSD | 100,000 | USD | 0.0001 | 10 USD | 0.00001 | 1 USD |
| USDCAD | 100,000 | CAD | 0.0001 | 10 CAD | 0.00001 | 1 CAD |
| USDCHF | 100,000 | CHF | 0.0001 | 10 CHF | 0.00001 | 1 CHF |
| USDJPY | 100,000 | JPY | 0.01 | 1,000 JPY | 0.001 | 100 JPY |
| XAUUSD | 10 oz | USD | 0.1 | 1 USD | 0.01 | 0.1 USD |

These are explicit offline simulation profiles, not verified specifications for any
broker, venue, or account. The profile table is configuration evidence, not a claim
that the application can infer a user's broker contract from a symbol name. In particular, gold contract sizes vary materially between
providers; the 10 oz XAUUSD profile preserves the repository's prior modeled pip value
and must not be interpreted as universal.

All profiles currently use 0.01 minimum lot, 0.01 lot step, and 50.00 maximum lots.
These are simulation constraints, not broker-certified order constraints.

## Currency conversion

Rates are supplied as quote-per-base values, e.g. `USDJPY=155` means one USD is
155 JPY. The conversion graph supports direct and inverse edges and deterministic
multi-hop paths. It rejects non-finite, zero, negative, malformed, or missing rates.
There is no parity fallback and no guessed rate.

For existing USD-base instruments with non-USD quote currency, the compatibility
sizing facade uses the instrument entry price as the explicit pair conversion rate.
For crosses whose quote currency cannot be converted from the provided rates,
callers must supply the required conversion graph; sizing fails closed otherwise.

## Important boundaries

- No broker connection, live execution, automated order placement, or Telegram dispatch.
- Contract profiles are operator-editable simulation assumptions only.
- Spread remains a separate modeled cost and is not included in stop-risk sizing here.
- Slippage, commission, swap, and portfolio-level cross-symbol exposure are not
  solved by this change; they remain separate execution-cost and portfolio-ledger work.
- A production broker profile would require a separately verified specification source
  and explicit user selection. This engine does not infer one.
