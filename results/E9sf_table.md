# E9sf results (mean of 3 repeats; Δ = reduction vs C0, positive = faster)

| wl | cfg | DB s (mean) | ΔDB % [paired min, max] | attempt e2e med s | Δ % | task makespan med s | Δ % [paired min, max] | GB written | waits | mismatches | LIMIT diffs |
|---|---|---|---|---|---|---|---|---|---|---|---|
| N4 | C0 | 49155 | +0.0 [+0.0, +0.0] | 471.1 | +0.0 | 807.3 | +0.0 [+0.0, +0.0] | 0.0 | 0.0 | 0 | 0 |
| N4 | C1i | 37418 | +23.9 [+20.2, +29.7] | 304.1 | +35.5 | 549.3 | +32.0 [+26.2, +35.9] | 0.0 | 57.7 | 0 | 60 |
| N4 | C6 | 36948 | +24.8 [+16.0, +30.4] | 290.1 | +38.4 | 483.9 | +40.1 [+26.8, +48.3] | 29.0 | 68.0 | 0 | 60 |

Excluded (incomplete) runs: none

## Hypotheses (src/axr/bench/PLAN_E9.md)
- A1: {"N4": {"delta": 0.9555336563921379, "paired": [7.534908318119828, 0.7320617078393394, -5.69456991153372], "holds": false}}
- A3: {"mismatches_all_configs": 0, "pass": true}
- A4: {"N4": {"C0": {"db_s": 0.0, "e2e_mean_s": 0.0, "e2e_med_s": 0.0, "makespan_med_s": 0.0}, "C1i": {"db_s": 23.877714319871245, "e2e_mean_s": 23.67492622495976, "e2e_med_s": 35.4616285135964, "makespan_med_s": 31.956802507364156}, "C6": {"db_s": 24.833247976263383, "e2e_mean_s": 24.622300376042983, "e2e_med_s": 38.41732604985093, "makespan_med_s": 40.06218797987764}}}
- C1i_minus_C1: {}
- C6_minus_C5: {}
- load_flagged_ge_40: ["E9sf_N4_C0_r1", "E9sf_N4_C0_r2", "E9sf_N4_C0_r3", "E9sf_N4_C1i_r1", "E9sf_N4_C1i_r2", "E9sf_N4_C1i_r3", "E9sf_N4_C6_r1", "E9sf_N4_C6_r2", "E9sf_N4_C6_r3"]
