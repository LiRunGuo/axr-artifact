# E7 results (mean of 3 repeats; Δ = reduction vs C0, positive = faster)

| wl | cfg | DB s (mean) | ΔDB % [paired min, max] | attempt e2e med s | Δ % | task makespan med s | Δ % [paired min, max] | GB written | waits | mismatches | LIMIT diffs |
|---|---|---|---|---|---|---|---|---|---|---|---|
| H4o | C0 | 2743 | +0.0 [+0.0, +0.0] | 16.4 | +0.0 | 31.0 | +0.0 [+0.0, +0.0] | 0.0 | 0.0 | 0 | 0 |
| H4o | C1 | 2514 | +8.4 [-1.5, +13.7] | 14.4 | +12.1 | 22.6 | +27.0 [+5.3, +38.3] | 0.0 | 0.0 | 0 | 102 |
| H4o | C1i | 2332 | +15.0 [+9.2, +20.7] | 12.5 | +23.7 | 19.9 | +35.6 [+18.0, +46.3] | 0.0 | 9.3 | 0 | 102 |
| H4o | C5 | 2403 | +12.4 [+11.7, +12.8] | 12.9 | +21.3 | 17.6 | +43.3 [+35.3, +48.8] | 45.0 | 0.0 | 0 | 102 |
| H4o | C6 | 2347 | +14.4 [+11.6, +15.9] | 12.1 | +26.4 | 17.7 | +42.8 [+32.5, +47.5] | 45.0 | 13.0 | 0 | 90 |

Excluded (incomplete) runs: none

## Hypotheses (pilot/agentdb_obf/PLAN.md)
- O2: {"value": 14.4358620316979, "mismatches_all_configs": 0, "pass": false}
- O3: {"delta": -0.5683815926225027, "paired": [0.8521508676835883, -4.816568597735136, 2.400804206439034], "subtree_claim_allowed": false}
- O4: {"C6_minus_C5": 2.019706384732679, "C5_minus_C1": 4.039193168605459, "C1i_minus_C1": 6.627281145960641, "C6_makespan": 42.82206809476564, "C6_ete": 26.413803307731243, "untouched_ratio_C6": 1.0736207435565226}
