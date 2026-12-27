# Phase 7.3 Hyperparameter Sensitivity & Compute-Budget Tuning Summary

- **Representative Boards** (from `benchmarks/real/board_manifest.json`):
  - **Small**: `kicad-workshop_fancyboard` (`2L`, `extra_fixed=[]`, `ignore_nets=[]`)
  - **Medium**: `data-manager_data-manager` (`2L`, `extra_fixed=['U1']`, `ignore_nets=[]`)
  - **Large**: `led_array_atmega8_led_array` (`2L`, `extra_fixed=[]`, `ignore_nets=[]`)
- **Seeds**: `[42, 123]` (using Phase 7.3a `PARAMS["seed"]` deterministic seeding)
- **External Evaluator**: `freerouting-1.7.0.jar` (`-mt 0`, `--max-passes 50`, `--timeout 300s`) + KiCad 10.0 DRC
- **Budget Tiers**:
  - `B1_low`: `group=25/40` (route `16`), `out=30/80` (route `16`, combine `32`, reroute `20`, `top_n=5`)
  - `B2_mid`: `group=30/60` (route `24`), `out=40/150` (route `30`, combine `60`, reroute `25`, `top_n=8`)
  - `B3_high`: `group=40/80` (route `32`), `out=50/240` (route `48`, combine `96`, reroute `30`, `top_n=10`)

## 0. Human Baselines on Representative Boards (from Phase 7.1 Audit)

| Board | Tier | Human-Orig Comp / Wire / Vias / Rt-DRC | Human-FR Comp / Wire / Vias / Rt-DRC / FR Time |
| --- | :---: | :---: | :---: |
| `kicad-workshop_fancyboard` | Small | 100.00% / 521.2mm / 8v / 0 | 98.18% / 509.9mm / 1v / 0 / 2.51s |
| `data-manager_data-manager` | Medium | 100.00% / 1349.3mm / 50v / 11 | 100.00% / 1415.2mm / 38v / 13 / 16.36s |
| `led_array_atmega8_led_array` | Large | 100.00% / 1714.9mm / 5v / 0 | 100.00% / 1532.9mm / 0v / 0 / 3.30s |

## 1. `board_oob_penalty` Sensitivity Sweep (`{1000.0, 2000.0, 5000.0}`, `B1_low`)

| Board | Tier | Config | Seed | GA Time (s) | Internal Fitness | Overlap | Mov OOB (cnt / max mm) | FR Time (s) | Completion | Wire Len (mm) | Vias | Routing DRC (Δ vs Orig) |
| --- | :---: | --- | :---: | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: | :---: |
| `kicad-workshop_fancyboard` | Small | `oob=1000, g=1.0` | 42 | 49.50 | 84697.8 | 0 | 1 / +0.75 | 4.39 | 98.18% | 673.3 | 10 | 1 (+1) |
| `kicad-workshop_fancyboard` | Small | `oob=1000, g=1.0` | 123 | 46.30 | 80052.0 | 0 | 1 / +0.32 | 3.83 | 100.00% | 634.1 | 12 | 4 (+4) |
| `kicad-workshop_fancyboard` | Small | **`oob=1000, g=1.0` (Mean)** | avg | **47.90** | **82374.9** | **0** | **1.0 / +0.54** | **4.11** | **99.09%** | **653.7** | **11.0** | **2.5** (+2.5) |
| `kicad-workshop_fancyboard` | Small | `oob=2000, g=1.0` | 42 | 48.10 | 122646.9 | 0 | 1 / +0.75 | 7.31 | 98.18% | 875.6 | 18 | 1 (+1) |
| `kicad-workshop_fancyboard` | Small | `oob=2000, g=1.0` | 123 | 45.93 | 69412.5 | 0 | 0 / +0.00 | 3.76 | 100.00% | 665.4 | 9 | 3 (+3) |
| `kicad-workshop_fancyboard` | Small | **`oob=2000, g=1.0` (Mean)** | avg | **47.02** | **96029.7** | **0** | **0.5 / +0.38** | **5.54** | **99.09%** | **770.5** | **13.5** | **2.0** (+2.0) |
| `kicad-workshop_fancyboard` | Small | `oob=5000, g=1.0` | 42 | 50.48 | 84421.6 | 0 | 0 / +0.00 | 13.63 | 98.18% | 858.5 | 19 | 15 (+15) |
| `kicad-workshop_fancyboard` | Small | `oob=5000, g=1.0` | 123 | 40.81 | 79172.0 | 0 | 0 / +0.00 | 4.29 | 100.00% | 679.2 | 15 | 0 (+0) |
| `kicad-workshop_fancyboard` | Small | **`oob=5000, g=1.0` (Mean)** | avg | **45.64** | **81796.8** | **0** | **0.0 / +0.00** | **8.96** | **99.09%** | **768.8** | **17.0** | **7.5** (+7.5) |
| `data-manager_data-manager` | Medium | `oob=1000, g=1.0` | 42 | 25.41 | 4055641.9 | 3869846 | 6 / +7.63 | 180.42 | 75.51% | 1262.2 | 33 | 36 (+25) |
| `data-manager_data-manager` | Medium | `oob=1000, g=1.0` | 123 | 33.61 | 4049196.1 | 3869846 | 6 / +8.68 | 24.51 | 79.59% | 1367.6 | 28 | 23 (+12) |
| `data-manager_data-manager` | Medium | **`oob=1000, g=1.0` (Mean)** | avg | **29.51** | **4052419.0** | **3869846** | **6.0 / +8.15** | **102.46** | **77.55%** | **1314.9** | **30.5** | **29.5** (+18.5) |
| `data-manager_data-manager` | Medium | `oob=2000, g=1.0` | 42 | 23.63 | 4037157.0 | 3869846 | 2 / +7.63 | 139.71 | 84.69% | 1311.9 | 35 | 24 (+13) |
| `data-manager_data-manager` | Medium | `oob=2000, g=1.0` | 123 | 31.17 | 4051509.7 | 3869846 | 3 / +8.68 | 20.91 | 83.67% | 1275.3 | 29 | 28 (+17) |
| `data-manager_data-manager` | Medium | **`oob=2000, g=1.0` (Mean)** | avg | **27.40** | **4044333.4** | **3869846** | **2.5 / +8.15** | **80.31** | **84.18%** | **1293.6** | **32.0** | **26.0** (+15.0) |
| `data-manager_data-manager` | Medium | `oob=5000, g=1.0` | 42 | 22.75 | 4084631.4 | 3869846 | 2 / +5.86 | 71.17 | 93.88% | 1502.5 | 45 | 40 (+29) |
| `data-manager_data-manager` | Medium | `oob=5000, g=1.0` | 123 | 27.44 | 4079244.6 | 3869846 | 1 / +8.68 | 18.63 | 86.73% | 1308.2 | 30 | 21 (+10) |
| `data-manager_data-manager` | Medium | **`oob=5000, g=1.0` (Mean)** | avg | **25.09** | **4081938.0** | **3869846** | **1.5 / +7.27** | **44.90** | **90.31%** | **1405.3** | **37.5** | **30.5** (+19.5) |
| `led_array_atmega8_led_array` | Large | `oob=1000, g=1.5` | 42 | 15.11 | 521618.9 | 69747 | 14 / +33.00 | 20.07 | 69.53% | 1742.4 | 7 | 27 (+27) |
| `led_array_atmega8_led_array` | Large | `oob=1000, g=1.5` | 123 | 17.29 | 671080.3 | 252125 | 16 / +15.43 | 19.16 | 67.19% | 1498.4 | 3 | 9 (+9) |
| `led_array_atmega8_led_array` | Large | **`oob=1000, g=1.5` (Mean)** | avg | **16.20** | **596349.6** | **160936** | **15.0 / +24.22** | **19.61** | **68.36%** | **1620.4** | **5.0** | **18.0** (+18.0) |
| `led_array_atmega8_led_array` | Large | `oob=2000, g=1.5` | 42 | 16.31 | 790621.4 | 152359 | 16 / +22.69 | 31.41 | 72.66% | 2051.5 | 12 | 16 (+16) |
| `led_array_atmega8_led_array` | Large | `oob=2000, g=1.5` | 123 | 16.79 | 774327.3 | 275867 | 15 / +18.04 | 21.27 | 66.41% | 1544.5 | 6 | 18 (+18) |
| `led_array_atmega8_led_array` | Large | **`oob=2000, g=1.5` (Mean)** | avg | **16.55** | **782474.4** | **214113** | **15.5 / +20.37** | **26.34** | **69.53%** | **1798.0** | **9.0** | **17.0** (+17.0) |
| `led_array_atmega8_led_array` | Large | `oob=5000, g=1.5` | 42 | 16.30 | 780166.8 | 140112 | 7 / +12.51 | 19.41 | 80.47% | 2067.7 | 7 | 30 (+30) |
| `led_array_atmega8_led_array` | Large | `oob=5000, g=1.5` | 123 | 14.92 | 641300.4 | 0 | 7 / +18.04 | 16.61 | 76.56% | 1816.0 | 9 | 20 (+20) |
| `led_array_atmega8_led_array` | Large | **`oob=5000, g=1.5` (Mean)** | avg | **15.61** | **710733.6** | **70056** | **7.0 / +15.28** | **18.01** | **78.52%** | **1941.8** | **8.0** | **25.0** (+25.0) |

## 2. `grid_res` Comparison (`B1_low`, `board_oob_penalty=2000`)

| Board | Tier | Config | Seed | GA Time (s) | Internal Fitness | Overlap | Mov OOB (cnt / max mm) | FR Time (s) | Completion | Wire Len (mm) | Vias | Routing DRC (Δ vs Orig) |
| --- | :---: | --- | :---: | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: | :---: |
| `kicad-workshop_fancyboard` | Small | `g=1.0, oob=2000` | 42 | 48.10 | 122646.9 | 0 | 1 / +0.75 | 7.31 | 98.18% | 875.6 | 18 | 1 (+1) |
| `kicad-workshop_fancyboard` | Small | `g=1.0, oob=2000` | 123 | 45.93 | 69412.5 | 0 | 0 / +0.00 | 3.76 | 100.00% | 665.4 | 9 | 3 (+3) |
| `kicad-workshop_fancyboard` | Small | **`g=1.0, oob=2000` (Mean)** | avg | **47.02** | **96029.7** | **0** | **0.5 / +0.38** | **5.54** | **99.09%** | **770.5** | **13.5** | **2.0** (+2.0) |
| `data-manager_data-manager` | Medium | `g=1.0, oob=2000` | 42 | 23.63 | 4037157.0 | 3869846 | 2 / +7.63 | 139.71 | 84.69% | 1311.9 | 35 | 24 (+13) |
| `data-manager_data-manager` | Medium | `g=1.0, oob=2000` | 123 | 31.17 | 4051509.7 | 3869846 | 3 / +8.68 | 20.91 | 83.67% | 1275.3 | 29 | 28 (+17) |
| `data-manager_data-manager` | Medium | **`g=1.0, oob=2000` (Mean)** | avg | **27.40** | **4044333.4** | **3869846** | **2.5 / +8.15** | **80.31** | **84.18%** | **1293.6** | **32.0** | **26.0** (+15.0) |
| `data-manager_data-manager` | Medium | `g=1.5, oob=2000` | 42 | 52.28 | 4091954.9 | 3869846 | 4 / +11.93 | 116.96 | 75.51% | 1258.6 | 25 | 41 (+30) |
| `data-manager_data-manager` | Medium | `g=1.5, oob=2000` | 123 | 56.99 | 4101356.2 | 3869846 | 6 / +11.28 | 35.05 | 79.59% | 1387.8 | 34 | 16 (+5) |
| `data-manager_data-manager` | Medium | **`g=1.5, oob=2000` (Mean)** | avg | **54.64** | **4096655.5** | **3869846** | **5.0 / +11.61** | **76.01** | **77.55%** | **1323.2** | **29.5** | **28.5** (+17.5) |
| `led_array_atmega8_led_array` | Large | `g=1.0, oob=2000` | 42 | 89.84 | 467661.5 | 0 | 11 / +11.63 | 61.82 | 72.66% | 1651.7 | 4 | 14 (+14) |
| `led_array_atmega8_led_array` | Large | `g=1.0, oob=2000` | 123 | 29.31 | 654365.9 | 0 | 16 / +22.83 | 26.37 | 65.62% | 1558.8 | 5 | 12 (+12) |
| `led_array_atmega8_led_array` | Large | **`g=1.0, oob=2000` (Mean)** | avg | **59.58** | **561013.7** | **0** | **13.5 / +17.23** | **44.10** | **69.14%** | **1605.2** | **4.5** | **13.0** (+13.0) |
| `led_array_atmega8_led_array` | Large | `g=1.5, oob=2000` | 42 | 16.31 | 790621.4 | 152359 | 16 / +22.69 | 31.41 | 72.66% | 2051.5 | 12 | 16 (+16) |
| `led_array_atmega8_led_array` | Large | `g=1.5, oob=2000` | 123 | 16.79 | 774327.3 | 275867 | 15 / +18.04 | 21.27 | 66.41% | 1544.5 | 6 | 18 (+18) |
| `led_array_atmega8_led_array` | Large | **`g=1.5, oob=2000` (Mean)** | avg | **16.55** | **782474.4** | **214113** | **15.5 / +20.37** | **26.34** | **69.53%** | **1798.0** | **9.0** | **17.0** (+17.0) |
| `led_array_atmega8_led_array` | Large | `g=2.0, oob=2000` | 42 | 50.16 | 484001.6 | 38287 | 12 / +20.90 | 24.00 | 79.69% | 2070.1 | 6 | 23 (+23) |
| `led_array_atmega8_led_array` | Large | `g=2.0, oob=2000` | 123 | 23.83 | 692994.3 | 221718 | 12 / +18.37 | 19.84 | 71.88% | 1684.0 | 9 | 18 (+18) |
| `led_array_atmega8_led_array` | Large | **`g=2.0, oob=2000` (Mean)** | avg | **36.99** | **588498.0** | **130002** | **12.0 / +19.64** | **21.92** | **75.78%** | **1877.1** | **7.5** | **20.5** (+20.5) |

## 3. Population / Generation Tier Scaling (`B1_low` vs `B2_mid` vs `B3_high`, `oob=2000`)

| Board | Tier | Config | Seed | GA Time (s) | Internal Fitness | Overlap | Mov OOB (cnt / max mm) | FR Time (s) | Completion | Wire Len (mm) | Vias | Routing DRC (Δ vs Orig) |
| --- | :---: | --- | :---: | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: | :---: |
| `kicad-workshop_fancyboard` | Small | `B1_low, g=1.0` | 42 | 48.10 | 122646.9 | 0 | 1 / +0.75 | 7.31 | 98.18% | 875.6 | 18 | 1 (+1) |
| `kicad-workshop_fancyboard` | Small | `B1_low, g=1.0` | 123 | 45.93 | 69412.5 | 0 | 0 / +0.00 | 3.76 | 100.00% | 665.4 | 9 | 3 (+3) |
| `kicad-workshop_fancyboard` | Small | **`B1_low, g=1.0` (Mean)** | avg | **47.02** | **96029.7** | **0** | **0.5 / +0.38** | **5.54** | **99.09%** | **770.5** | **13.5** | **2.0** (+2.0) |
| `kicad-workshop_fancyboard` | Small | `B2_mid, g=1.0` | 42 | 87.43 | 79538.8 | 0 | 1 / +1.39 | 8.84 | 94.55% | 853.3 | 22 | 20 (+20) |
| `kicad-workshop_fancyboard` | Small | `B2_mid, g=1.0` | 123 | 96.23 | 78618.9 | 0 | 0 / +0.00 | 5.26 | 98.18% | 800.1 | 6 | 0 (+0) |
| `kicad-workshop_fancyboard` | Small | **`B2_mid, g=1.0` (Mean)** | avg | **91.83** | **79078.9** | **0** | **0.5 / +0.69** | **7.05** | **96.37%** | **826.7** | **14.0** | **10.0** (+10.0) |
| `kicad-workshop_fancyboard` | Small | `B3_high, g=1.0` | 42 | 172.48 | 71636.5 | 0 | 0 / +0.00 | 4.78 | 100.00% | 893.0 | 14 | 2 (+2) |
| `kicad-workshop_fancyboard` | Small | `B3_high, g=1.0` | 123 | 188.96 | 73838.2 | 0 | 0 / +0.00 | 6.33 | 100.00% | 702.7 | 13 | 3 (+3) |
| `kicad-workshop_fancyboard` | Small | **`B3_high, g=1.0` (Mean)** | avg | **180.72** | **72737.3** | **0** | **0.0 / +0.00** | **5.56** | **100.00%** | **797.9** | **13.5** | **2.5** (+2.5) |
| `data-manager_data-manager` | Medium | `B1_low, g=1.0` | 42 | 23.63 | 4037157.0 | 3869846 | 2 / +7.63 | 139.71 | 84.69% | 1311.9 | 35 | 24 (+13) |
| `data-manager_data-manager` | Medium | `B1_low, g=1.0` | 123 | 31.17 | 4051509.7 | 3869846 | 3 / +8.68 | 20.91 | 83.67% | 1275.3 | 29 | 28 (+17) |
| `data-manager_data-manager` | Medium | **`B1_low, g=1.0` (Mean)** | avg | **27.40** | **4044333.4** | **3869846** | **2.5 / +8.15** | **80.31** | **84.18%** | **1293.6** | **32.0** | **26.0** (+15.0) |
| `data-manager_data-manager` | Medium | `B2_mid, g=1.0` | 42 | 63.11 | 4136253.5 | 3869846 | 8 / +10.30 | 31.54 | 74.49% | 1331.2 | 27 | 20 (+9) |
| `data-manager_data-manager` | Medium | `B2_mid, g=1.0` | 123 | 88.85 | 4332115.2 | 4063074 | 8 / +8.97 | 51.99 | 77.55% | 1398.2 | 28 | 19 (+8) |
| `data-manager_data-manager` | Medium | **`B2_mid, g=1.0` (Mean)** | avg | **75.98** | **4234184.4** | **3966460** | **8.0 / +9.63** | **41.76** | **76.02%** | **1364.7** | **27.5** | **19.5** (+8.5) |
| `data-manager_data-manager` | Medium | `B3_high, g=1.0` | 42 | 136.73 | 4044608.6 | 3869846 | 2 / +9.32 | 18.75 | 90.82% | 1492.1 | 45 | 29 (+18) |
| `data-manager_data-manager` | Medium | `B3_high, g=1.0` | 123 | 117.57 | 4041657.8 | 3869846 | 2 / +5.66 | 18.82 | 92.86% | 1567.7 | 42 | 20 (+9) |
| `data-manager_data-manager` | Medium | **`B3_high, g=1.0` (Mean)** | avg | **127.15** | **4043133.2** | **3869846** | **2.0 / +7.49** | **18.79** | **91.84%** | **1529.9** | **43.5** | **24.5** (+13.5) |
| `led_array_atmega8_led_array` | Large | `B1_low, g=1.5` | 42 | 16.31 | 790621.4 | 152359 | 16 / +22.69 | 31.41 | 72.66% | 2051.5 | 12 | 16 (+16) |
| `led_array_atmega8_led_array` | Large | `B1_low, g=1.5` | 123 | 16.79 | 774327.3 | 275867 | 15 / +18.04 | 21.27 | 66.41% | 1544.5 | 6 | 18 (+18) |
| `led_array_atmega8_led_array` | Large | **`B1_low, g=1.5` (Mean)** | avg | **16.55** | **782474.4** | **214113** | **15.5 / +20.37** | **26.34** | **69.53%** | **1798.0** | **9.0** | **17.0** (+17.0) |
| `led_array_atmega8_led_array` | Large | `B2_mid, g=1.5` | 42 | 27.00 | 415981.6 | 0 | 9 / +26.00 | 18.58 | 78.12% | 1787.8 | 6 | 22 (+22) |
| `led_array_atmega8_led_array` | Large | `B2_mid, g=1.5` | 123 | 27.68 | 309519.2 | 0 | 6 / +16.85 | 242.98 | 77.34% | 1787.4 | 7 | 19 (+19) |
| `led_array_atmega8_led_array` | Large | **`B2_mid, g=1.5` (Mean)** | avg | **27.34** | **362750.4** | **0** | **7.5 / +21.42** | **130.78** | **77.73%** | **1787.6** | **6.5** | **20.5** (+20.5) |
| `led_array_atmega8_led_array` | Large | `B3_high, g=1.5` | 42 | 51.57 | 428343.3 | 0 | 5 / +14.20 | 19.91 | 79.69% | 1737.0 | 8 | 25 (+25) |
| `led_array_atmega8_led_array` | Large | `B3_high, g=1.5` | 123 | 39.44 | 446715.8 | 0 | 11 / +14.54 | 34.92 | 81.25% | 2069.3 | 9 | 21 (+21) |
| `led_array_atmega8_led_array` | Large | **`B3_high, g=1.5` (Mean)** | avg | **45.50** | **437529.5** | **0** | **8.0 / +14.37** | **27.42** | **80.47%** | **1903.1** | **8.5** | **23.0** (+23.0) |

## 3b. High-Budget Confirmation: `board_oob_penalty=2000` vs `5000` (`B2_mid` / `B3_high`)

To verify whether `oob=5000`'s `B1_low` advantage persists at higher generation budgets or induces premature boundary-wall congestion, we ran a 6-run confirmation at `oob=5000` (`Small` at `B2_mid`, `Medium` & `Large` at `B3_high`, seeds `42, 123`):

| Board | Tier | Budget & Grid | `oob=2000` Mean (GA / FR / Mov OOB / Comp / Wire / Rt-DRC) | `oob=5000` Mean (GA / FR / Mov OOB / Comp / Wire / Rt-DRC) | Winner |
| --- | :---: | :---: | :---: | :---: | :---: |
| `kicad-workshop_fancyboard` | Small | `B2_mid, g=1.0` | `91.8s / 7.1s / 0.5 (+0.69mm) / 96.37% / 826.7mm / 10.0` | `87.3s / 8.4s / 0.5 (+0.62mm) / 96.37% / 901.4mm / 7.5` | `2000` *(shorter wire; `100.00%`, `0.0` OOB, `2.5` DRC at `B3_high`)* |
| `data-manager_data-manager` | Medium | `B3_high, g=1.0` | **`127.2s / 18.8s / 2.0 (+7.49mm) / 91.84% / 1529.9mm / 24.5`** | `103.3s / 102.4s / 6.0 (+7.85mm) / 80.61% / 1370.4mm / 29.5` | **`2000` (decisive)** *(`+11.23%` comp, `5.4×` faster FR, `0` movable overlap)* |
| `led_array_atmega8_led_array` | Large | `B3_high, g=1.5` | **`45.5s / 27.4s / 8.0 (+14.37mm) / 80.47% (±0.8%) / 1903.1mm / 23.0`** | `59.3s / 14.8s / 7.5 (+18.63mm) / 81.25% (±6.3%) / 1799.8mm / 15.0` | **Tie / `2000`** *(faster GA, smaller max overhang & much lower variance)* |

> **Why `board_oob_penalty = 2000.0` wins over `5000.0` at full generations**: Relative to `base_component_overlap_penalty = 6000.0`, `5000.0` makes the board boundary almost as stiff as component overlap, trapping dense groups against fixed edge connectors (e.g., `data-manager_data-manager` seed 42 got stuck with `ov=4.12M`, `9` OOB, `76.53%` comp, `177s` FR). `2000.0` maintains a clean `1 : 3` ratio that suppresses OOB smoothly without freezing Stage I exploration.

## 4. Total Compute Budget Estimation (10 Boards × 7 Methods × 20 / 30 Repeats)

Enabled suite composition in `board_manifest.json`: **10 boards** = **3 Small** + **4 Medium** + **3 Large**.

Per-tier representative runtimes are measured from `kicad-workshop_fancyboard` (Small, `g=1.0`), `data-manager_data-manager` (Medium, `g=1.0`), and `led_array_atmega8_led_array` (Large, `g=1.5`) at `board_oob_penalty=2000.0`.

| Budget Tier | Tier Mean GA (S / M / L) | Tier Mean FR Eval (S / M / L) | 10-Board 1× Pass (GA / FR) | 10×7×20 = 1,400 Runs (GA / FR / Total) | 10×7×30 = 2,100 Runs (GA / FR / Total) |
| --- | :---: | :---: | :---: | :---: | :---: |
| **`B1_low`** | 47.0s / 27.4s / 16.6s | 8.4s / 83.1s / 29.2s | 5.0m / 7.4m | **11.7h** / 17.3h / **29.0h** (1.21d) | **17.5h** / 26.0h / **43.5h** (1.81d) |
| **`B2_mid`** | 91.8s / 76.0s / 27.3s | 9.9s / 44.6s / 133.6s | 11.0m / 10.1m | **25.7h** / 23.7h / **49.4h** (2.06d) | **38.6h** / 35.5h / **74.1h** (3.09d) |
| **`Hybrid (Recommended)`** *(S=`B2_mid`, M/L=`B3_high`)* | 91.8s / 127.2s / 45.5s | 9.9s / 21.6s / 30.2s | 15.3m / 3.4m | **35.8h** / 8.0h / **43.8h** (1.83d) | **53.7h** / 12.1h / **65.8h** (2.74d) |
| **`B3_high`** *(uniform)* | 180.7s / 127.2s / 45.5s | 8.4s / 21.6s / 30.2s | 19.8m / 3.4m | **46.2h** / 7.9h / **54.0h** (2.25d) | **69.3h** / 11.8h / **81.1h** (3.38d) |

### Practical Breakdown for the 7-Method Journal Suite

- **2 Deterministic Baselines (`Human-Orig`, `Human-FR`)**: Already audited `1×` per board in Phase 7.1 (`~110 s` total, `0 s` GA time).
- **5 Stochastic GA Methods (`Ours-Full`, `w/o Ghost Pins`, `w/o Annealed Softmax`, `w/o PR&R`, `Stage I Only`)**:
  - Note: `w/o PR&R` (`out_full_reroute_interval=1`) performs full global rerouting on every Stage II generation (~`2.5×–5×` slower than `Ours-Full`), whereas `Stage I Only` skips Stage II (~`0.6×–0.8×`). Thus the 5 stochastic GA methods combined take roughly **`~6.5×–8.5×`** the GA time of a single `Ours-Full` sweep (closely bracketing the nominal `7×` upper-bound formula above), while FreeRouting external evaluation runs `5×` (not `7×`, ~`5.7h` for 20 repeats / `8.6h` for 30 repeats under `Hybrid`).
- **Dense Large-Board Caveat**: `Electronics-MainBoard_MainBoard` (`89` comps, `97` nets, `ignore_nets=["GND"]`) and `a123-battery-integration_BCM` (`67` comps, `4L`, `ignore_nets=["GND"]`) have more nets than `led_array_atmega8_led_array` (`25` nets), so real 10-board GA wall-clock time may be `~1.3×–1.8×` the representative estimate; using `grid_res=1.5` (or `2.0` on `Electronics-MainBoard_MainBoard` if needed) keeps them bounded.

## 5. Final Recommended Configuration (`experiments/config_full.json`)

1. **`board_oob_penalty = 2000.0`** (updated default in `tools/kicad_to_json.py` and `experiments/config_full.json`): strong OOB suppression without `5000.0`'s stiff-wall trap on dense boards.
2. **`grid_res`**:
   - **Small & Medium**: `1.0` (`2×` faster GA and `+6.6%` higher completion than `1.5` on `data-manager_data-manager`, because fine-pitch SMD pads collapse onto shared cells at `1.5`).
   - **Large**: `1.5` (`3.6×` faster GA than `1.0` and `2.2×` faster than `2.0` on `led_array_atmega8_led_array`, achieving `0` internal overlap and `80.47%` completion at `B3_high`).
3. **Population / Generation Tiers (`Hybrid` active in `experiments/config_full.json`)**:
   - **Small**: `B2_mid` (`group=30/60`, `out=40/150`, `combine=60`, `reroute=25`, `top_n=8`) — or optionally bump Small to `B3_high` (`+10.4h` for 20 repeats) if targeting `100.00%` / `0` OOB on dense Small boards like `kicad-workshop_fancyboard`.
   - **Medium & Large**: `B3_high` (`group=40/80`, `out=50/240`, `combine=96`, `reroute=30`, `top_n=10`) — critically cuts FreeRouting time by `3×–4×` while lifting Medium completion to `91.84%` and Large completion to `80.47%` (`0` overlap).
4. **Recommended repeat count**: **20 repeats** (`~44h` serial under `Hybrid`, ~`1.8` days) fits a weekend desktop run comfortably; **30 repeats** (`~66h`, ~`2.7` days) is feasible with checkpoint/resume across 3 days.
