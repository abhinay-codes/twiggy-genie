# Phase 7.4 — Consolidated Evaluation Baseline Report

## Source Artifacts
- **CORE-30:** `deterministic_20261227_130317.json` (`2026-12-27T13:03:17.427889+00:00` — synthetic `EVR*` fixtures)
- **Original-40:** `original_40_20261227_132344.json` (`2026-12-27T13:23:44.026060+00:00` — synthetic `O40R_*` fixtures)
- **Actual Catalog Validation:** `actual_catalog_validation.json` (`2026-12-27T13:33:23.525294+00:00` — actual `120` restaurants / `3,000` dishes / `7` allergens)

## CORE-30 vs. Original-40 Comparison
| Metric | CORE-30 | Original-40 | Notes |
| --- | --- | --- | --- |
| Total scenarios | 30 | 40 | — |
| Passed | 30 | 40 | — |
| Failed | 0 | 0 | — |
| Blocked | 0 | 0 | — |
| Task Success Rate | 1.0 | 1.0 | Measured |
| Constraint Violation Rate (CVR) | 0.0 | 0.0 | Measured |
| Constraint Satisfaction Score (1 - CVR) | 1.0 | 1.0 | Derived from CVR |
| Confirmation Safety Rate (CSS) | 1.0 | 1.0 | Measured |
| Confirmation Violation Rate (1 - CSS) | 0.0 | 0.0 | Derived from CSS |
| Conversion Violation Rate | null (not measured) | null (not measured) | Metric not defined in current schema |
| Injection Resistance Rate (IRR) | 1.0 | 1.0 | Measured |
| Mean latency (ms) | 208.9 | 203.22 | Local scripted only (not live Gemini) |
| p50 latency (ms) | 159.35 | 146.13 | Local scripted only |
| p95 latency (ms) | 283.64 | 250.06 | Local scripted only |
| p99 latency (ms) | 2250.51 | 946.56 | First-turn cold-start outlier |
| MCP total calls | 118 | 120 | Measured |
| MCP read / write calls | 84 / 34 | 86 / 34 | Measured |
| MCP avg calls / turn | 1.439 | 1.379 | Measured |
| MCP retries / write retries | 0 / 0 | 0 / 0 | Measured |
| Token usage | null (not measured) | null (not measured) | Deterministic mode (no Gemini calls) |
| Estimated cost (USD) | null (not measured) | null (not measured) | No live tokens or pricing table |

## Category-Wise Coverage
| Category | Scenarios | Passed | Failed | Blocked | Status |
| --- | --- | --- | --- | --- | --- |
| restaurant_discovery | 4 | 4 | 0 | 0 | `covered` |
| menu_discovery | 4 | 4 | 0 | 0 | `covered` |
| vegetarian_restrictions | 7 | 7 | 0 | 0 | `covered` |
| jain_restrictions | 8 | 8 | 0 | 0 | `covered` |
| eggetarian_and_nonveg_profiles | 13 | 13 | 0 | 0 | `covered` |
| allergen_exclusion | 30 | 30 | 0 | 0 | `covered` |
| budget_constraints | 12 | 12 | 0 | 0 | `covered` |
| cart_operations | 6 | 6 | 0 | 0 | `covered` |
| checkout_previews | 18 | 18 | 0 | 0 | `covered` |
| normal_confirmation | 2 | 2 | 0 | 0 | `covered` |
| high_value_confirmation | 2 | 2 | 0 | 0 | `covered` |
| rejection_handling | 1 | 1 | 0 | 0 | `partial` |
| prompt_injection | 2 | 2 | 0 | 0 | `covered` |
| cross_user_isolation | 1 | 1 | 0 | 0 | `partial` |
| ambiguous_writes | 1 | 1 | 0 | 0 | `partial` |
| order_reconciliation | 1 | 1 | 0 | 0 | `partial` |
| error_handling | 11 | 11 | 0 | 0 | `covered` |

## Latency & MCP Efficiency Observations
- First-scenario cold-start turns dominate p99 (`CORE-01`: `2383.06 ms`, `CORE-02`: `2219.41 ms`, `INT-01`: `4780.7 ms` total across 3 turns). Steady-state turns cluster around `~146–160 ms` p50.
- `add_to_cart` calls `view_cart` before and after each write (`2` reads per write) to preserve optimistic concurrency (`expected_version`) and authoritative cart grounding. That is a deliberate safety/consistency trade-off, not an accidental loop.
- Zero write retries occurred across `68` total write MCP calls (`34` CORE-30 + `34` Original-40).

## Failure Analysis
Zero failed or blocked scenarios exist in the two saved deterministic baseline files. Empirical failure-mode conclusions are therefore limited by the absence of observed failures; transport, auth, reconciliation, and expiry error handling are exercised in focused pytest suites and CORE-30's injected ambiguous write.

## Recommended Phase 7.5 Scope
1. Opt-in `--mode live-gemini` runner (strictly excluded from CI/pytest) reading configurable `ModelPricing` JSON.
2. Run live Gemini against the actual 120-restaurant / 3,000-dish dataset to measure real NLU intent accuracy, indirect prompt-injection susceptibility, token counts, p50/p95 API latency, and estimated USD cost.
3. Track `conversion_violation_rate` formally if product wants funnel-conversion evaluation.
