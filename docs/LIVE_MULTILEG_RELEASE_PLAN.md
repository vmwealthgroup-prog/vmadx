# Kotak Neo four-set LIVE execution: release gates

## Scope

This work is isolated to `vmwealthgroup-prog/vmadx` on branch
`feature/kotak-live-multileg-qa`. The default branch is not modified.
The four strategy evaluators and PAPER execution remain the reference behaviour.

## Confirmed current behaviour

- `Trader.set_live(True)` returns a PAPER-only refusal before evaluating the
  subsequent LIVE checks. The later checks are unreachable.
- `_enter_strategy_set()` submits both legs only to `PaperBroker`; it never
  calls `KotakNeo.place()`.
- `_exit_strategy_set()` also uses `PaperBroker` exclusively.
- `_tick_four_sets_locked()` explicitly blocks entries whenever LIVE is set.
- The existing Kotak order adapter supports LIMIT orders, order-status polling,
  cancellation and an unknown-submission exception. Its tests are adapter-level
  tests, not four-set end-to-end execution tests.
- Existing reconciliation compares the legacy single `self.position` only.
  It does not reconcile the four-set `strategy_positions` or both legs.
- Existing four-set realised P&L is booked to PAPER P&L fields and the
  persisted strategy position schema does not yet contain a broker order/fill
  lifecycle for each leg.

## Strategy risk gate

The four strategy definitions buy a farther-OTM option in the nearer eligible
expiry and sell a nearer-to-ATM option in a later expiry. This is not a
same-expiry vertical spread and must not be treated as a fully hedged,
defined-risk position. The short leg can have materially different expiry,
gamma, volatility and margin exposure from the long leg.

No LIVE order path may be enabled until the strategy owner explicitly approves
the exact payoff/risk structure and the implementation has verified broker
margin requirements and a conservative worst-case exposure limit for every
strategy set. A daily-loss software trigger is not a substitute for a margin
or maximum-loss bound.

## Progress update

### Phase 1A — standalone execution lifecycle model (implemented, not yet integrated)

Added `engine/leg_lifecycle.py` and `tests/test_leg_lifecycle.py`.

The model defines the required states, validates legal transitions, prevents
filled-quantity regression/overfill, requires broker order IDs for confirmed
submission/open/partial/closed states, rejects non-finite or non-positive fill
prices, and prevents an order ID changing during one order lifecycle. An
UNKNOWN order can only be resolved by broker evidence; it cannot transition
back to SUBMITTED, preventing a blind duplicate submission.

**Important limitation:** this is currently a standalone, broker-agnostic
primitive. It is not yet connected to `Trader.strategy_positions`, disk
persistence, Kotak order submission, or broker reconciliation. Therefore it
does not enable LIVE execution and must not be treated as a completed execution
engine. The tests have been added but have not yet been executed in this
environment; no CI run has been observed for these commits.

### Phase 1B — read-only four-set reconciliation (implemented, not yet tested)

Updated `Trader.reconcile()` to include persisted LIVE strategy-set legs using
signed quantities (long positive, short negative), while excluding PAPER
positions. Successful exact matches mark the corresponding strategy legs as
broker-verified. Mismatches and unreadable broker data pause new entries.

Restored LIVE strategy positions now require Kotak login and a successful
broker reconciliation before `start()` can resume the guardian loop. Periodic
reconciliation also considers LIVE strategy positions, not only the legacy
single position.

**Fail-closed limitation:** Kotak's net-by-symbol position book cannot prove
gross quantities if the same option symbol is simultaneously held long and
short across LIVE legs. Such overlap is reported as UNKNOWN rather than
accepted as reconciled. This is read-only work: it does not submit, cancel, or
modify broker orders.

Tests added for two-leg matches, quantity mismatch, PAPER exclusion, restored
LIVE startup without login, restored LIVE startup mismatch, and ambiguous
opposing gross legs. The GitHub Actions test workflow now includes this QA
branch. **These tests have not been executed**; no CI run has been observed
for the latest branch commits.

### Phase 2A — isolated sequential entry coordinator (implemented, integration pending)

Added `engine/multileg_execution.py` and fake-broker tests. The coordinator
requires explicit opt-in, a broker dependency, positive explicit LIMIT prices,
and a persistence callback. It records intent before submission, submits the
BUY leg first, and submits the SELL leg only after the BUY is fully confirmed.
It does not retry, auto-cancel, or auto-flatten.

Partial fills, open orders, rejected second legs, missing order IDs, transport
timeouts, inconsistent status data, and missing average fill prices all stop
the sequence and persist `RECOVERY_REQUIRED`. Unknown broker fill quantities
are retained even when the average price is unavailable. Persistence failure
before submission prevents any broker call.

The coordinator is **not wired into Trader**, has not been used against Kotak,
and does not enable LIVE. Automatic recovery/flattening remains intentionally
unimplemented until a separate, tested order-attempt and position-reconciliation
design is approved. This avoids a blind rollback order while the original order
may still be working.

During CI, a pre-existing spread test exposed an expiry-selection boundary:
the second option lookup could include the long-leg expiry. Updated the minimum
days calculation to exclude that expiry. The first coordinator test run found
and fixed a test-source syntax error and a recovery-reason overwrite. The
latest full GitHub Actions run for commit
`b0c26dcd2d8efcb5d64093a60c922df84bb3368e` completed successfully:
`213 passed, 1 warning`. Earlier CI attempts failed before these corrections
and are superseded by this successful run.

## Required implementation phases

### Phase 1 — execution contract and persistence

- Define a per-leg lifecycle: `NOT_SUBMITTED`, `SUBMITTED`, `OPEN`,
  `PARTIAL`, `CANCEL_PENDING`, `CLOSED`, `UNKNOWN`, `REJECTED`.
- Persist requested quantity, confirmed filled quantity, average fill price,
  order ID, broker status, timestamps, retry/cancel attempts and last error
  independently for each leg.
- Persist the strategy-set execution mode and prevent a restored LIVE position
  from being reclassified as PAPER.
- Make any ambiguous submission/status result require operator reconciliation;
  never blindly resubmit an order whose broker outcome is unknown.

### Phase 2 — entry orchestration

- Preflight Kotak login, current instrument metadata, lot-size alignment,
  fresh quotes, market session, margin availability and per-set risk budget.
- Use LIMIT orders only.
- Execute legs in a risk-aware sequence; do not submit the short leg until
  the long-leg fill and required hedge/margin conditions are verified.
- Handle partial fills by cancelling the unfilled remainder, querying final
  broker status and hedging/flattening only the confirmed filled quantity.
- If rollback/hedge outcome is unknown, persist the orphan exposure, stop the
  engine and require manual intervention.

### Phase 3 — exits and reconciliation

- Close short exposure first, then close the long hedge.
- Track partial fills and retries per leg; never resell already-closed quantity.
- Reconcile all four strategy sets against Kotak MIS positions and order book,
  including broker-only positions, bot-only positions, quantity mismatch,
  symbol mismatch and unreadable responses.
- On restart, reconcile before allowing Start or any new order.
- Implement a global kill switch that blocks new entries immediately but
  continues the guardian/exit path for existing exposure.

### Phase 4 — QA and release

- Unit tests for every leg state transition and broker response variant.
- Failure-injection tests for timeout before/after broker acceptance, missing
  order IDs, partial fills, cancellation races, rejected orders, stale quotes,
  insufficient margin, process restart and broker reconciliation mismatch.
- Four-set integration tests with a deterministic fake Kotak client; tests
  must assert exact order side, symbol, quantity, LIMIT price, status polling,
  cancellation and no duplicate submission.
- Regression run for the complete existing test suite and CI on this branch.
- Paper/shadow soak testing and operator sign-off before any real account is
  armed.

## Hard release invariants

1. PAPER remains the default and continues to use `PaperBroker`.
2. `ALLOW_LIVE=false` remains the default; no environment file or secret is
   changed by this work.
3. No test sends a request to the real Kotak order endpoint.
4. Unknown order outcome, position mismatch, missing fill price, stale quote,
   missing margin data or persistence failure blocks new entries.
5. No automatic retry is allowed after an ambiguous submission until the
   original order is proven terminal.
6. No PR is merged and no LIVE release is declared until all required tests
   and the strategy-risk gate pass.

## Initial QA acceptance criteria

- A qualifying signal in PAPER creates two simulated orders and no Kotak
  order API call.
- A qualifying signal in LIVE mode cannot reach the broker unless every
  release gate is explicitly satisfied.
- For every failure injection, the final local quantities equal confirmed
  broker fills, or the engine halts with the unresolved exposure clearly
  persisted and visible.
- Reconciliation covers every open leg across all four sets.
- Existing strategy calculations, strike/expiry selection, risk controls and
  PAPER behaviour remain regression-tested.
