# Phase 7.1 Real PCB Benchmark Full Audit Summary

- **Boards Audited**: `10` (auto-discovered under `benchmarks/real/*/processed.kicad_pcb`)
- **FreeRouting Config**: `freerouting-1.7.0.jar` (`-mt 0`, `--max-passes 50`, `--timeout 300s`)
- **KiCad DRC**: KiCad 10.0 `kicad-cli pcb drc --format json --refill-zones --severity-all`
- **High-Fanout Threshold**: `>25` pins | **OOB Tolerance**: `>0.05 mm` outside `Edge.Cuts`
- **Manifest Generated**: `benchmarks/real/board_manifest.json` (`extra_fixed: []`, `ignore_nets: []`, pending manual review)

## 1. Board Structural Inventory (All 10 Boards)

| Board | Tier | Layers | Size (mm) | Area (mm²) | Comps (Tot / Fix / Mov / Skip) | Nets | High-Fanout Nets (>25p) | Orig OOB (Fix / Mov) |
| --- | :---: | :---: | :---: | ---: | :---: | ---: | --- | :---: |
| `dustbox_Dustbox` | Small | 2L | 58.15 × 58.15 | 3381.4 | 14 (5 / 9 / 5) | 7 | — | 0 / 0 |
| `kicad-workshop_fancyboard` | Small | 2L | 48.41 × 30.63 | 1482.8 | 17 (3 / 14 / 1) | 22 | — | 1 / 0 |
| `kitspace_OpenSpritzer_1.3` | Small | 2L | 57.70 × 85.20 | 4916.0 | 27 (0 / 27 / 1) | 18 | — | 0 / **3** |
| `kitspace_flypi_v2` | Medium | 2L | 76.15 × 85.12 | 6482.3 | 32 (16 / 16 / 3) | 34 | `GND` (35p) | 0 / 0 |
| `data-manager_data-manager` | Medium | 2L | 74.15 × 38.15 | 2828.8 | 36 (9 / 27 / 2) | 39 | — | 7 / **1** |
| `ChirpHardware_chirp` | Medium | 4L | 53.55 × 49.15 | 2632.0 | 38 (2 / 36 / 2) | 35 | `GND` (34p) | 0 / 0 |
| `linklayer_contact` | Medium | 2L | 36.10 × 61.20 | 2209.3 | 39 (8 / 31 / 1) | 25 | `GND` (30p) | 0 / 0 |
| `led_array_atmega8_led_array` | Large | 2L | 99.84 × 49.68 | 4960.3 | 63 (2 / 61 / 0) | 25 | — | 1 / 0 |
| `a123-battery-integration_BCM` | Large | 4L | 66.14 × 73.76 | 4878.5 | 67 (9 / 58 / 0) | 59 | `GND` (58p) | 0 / 0 |
| `Electronics-MainBoard_MainBoard` | Large | 2L | 120.15 × 68.15 | 8188.2 | 89 (18 / 71 / 0) | 97 | `GND` (87p) | 0 / 0 |

## 2. Full Baseline Comparison (`Human-Orig` vs `Human-FR`)

| Board | Tier | Layers | Path | Status | Completion | Unconnected | Wire Len (mm) | Vias | Total / Routing DRC | FR Time (s) |
| --- | :---: | :---: | --- | :---: | ---: | :---: | ---: | ---: | :---: | ---: |
| `dustbox_Dustbox` | Small | 2L | **Human-Orig** | `ok` | 100.00% | 0 / 14 | 283.02 | 0 | 5 / 5 | — |
| `dustbox_Dustbox` | Small | 2L | **Human-FR** | `ok` | 100.00% | 0 / 14 | 262.69 | 0 | 5 / 5 | 1.96 |
| `kicad-workshop_fancyboard` | Small | 2L | **Human-Orig** | `ok` | 100.00% | 0 / 55 | 521.18 | 8 | 49 / 0 | — |
| `kicad-workshop_fancyboard` | Small | 2L | **Human-FR** | `ok` | 98.18% | 1 / 55 | 509.95 | 1 | 49 / 0 | 2.51 |
| `kitspace_OpenSpritzer_1.3` | Small | 2L | **Human-Orig** | `ok` | 100.00% | 0 / 49 | 1067.27 | 4 | 10 / 6 | — |
| `kitspace_OpenSpritzer_1.3` | Small | 2L | **Human-FR** | `ok` | 100.00% | 0 / 49 | 918.16 | 1 | 11 / 6 | 2.61 |
| `kitspace_flypi_v2` | Medium | 2L | **Human-Orig** | `ok` | 100.00% | 0 / 91 | 1951.98 | 0 | 0 / 0 | — |
| `kitspace_flypi_v2` | Medium | 2L | **Human-FR** | `ok` | 100.00% | 0 / 91 | 1868.29 | 0 | 0 / 0 | 3.44 |
| `data-manager_data-manager` | Medium | 2L | **Human-Orig** | `ok` | 100.00% | 0 / 98 | 1349.25 | 50 | 31 / 11 | — |
| `data-manager_data-manager` | Medium | 2L | **Human-FR** | `ok` | 100.00% | 0 / 98 | 1415.20 | 38 | 33 / 13 | 16.36 |
| `ChirpHardware_chirp` | Medium | 4L | **Human-Orig** | `ok` | 100.00% | 0 / 100 | 839.12 | 18 | 29 / 0 | — |
| `ChirpHardware_chirp` | Medium | 4L | **Human-FR** | `ok` | 100.00% | 0 / 100 | 791.80 | 17 | 29 / 0 | 3.72 |
| `linklayer_contact` | Medium | 2L | **Human-Orig** | `ok` | 100.00% | 0 / 86 | 783.19 | 22 | 2 / 2 | — |
| `linklayer_contact` | Medium | 2L | **Human-FR** | `ok` | 100.00% | 0 / 86 | 794.85 | 6 | 5 / 5 | 4.36 |
| `led_array_atmega8_led_array` | Large | 2L | **Human-Orig** | `ok` | 100.00% | 0 / 128 | 1714.95 | 5 | 0 / 0 | — |
| `led_array_atmega8_led_array` | Large | 2L | **Human-FR** | `ok` | 100.00% | 0 / 128 | 1532.87 | 0 | 0 / 0 | 3.30 |
| `a123-battery-integration_BCM` | Large | 4L | **Human-Orig** | `ok` | 100.00% | 0 / 165 | 1571.49 | 30 | 0 / 0 | — |
| `a123-battery-integration_BCM` | Large | 4L | **Human-FR** | `ok` | 100.00% | 0 / 165 | 1589.70 | 22 | 0 / 0 | 5.00 |
| `Electronics-MainBoard_MainBoard` | Large | 2L | **Human-Orig** | `ok` | 100.00% | 0 / 285 | 3201.86 | 35 | 178 / 5 | — |
| `Electronics-MainBoard_MainBoard` | Large | 2L | **Human-FR** | `ok` | 100.00% | 0 / 285 | 2997.41 | 21 | 207 / 5 | 8.42 |

## 3. Non-Auto-Fixed Components Overhanging `Edge.Cuts` in `Human-Orig`

Lists all components NOT auto-locked by `J*` / `H*` / `^P\d+` that protrude beyond `Edge.Cuts` (`>0.05 mm`) in the designer's original placement. These are recorded in `board_manifest.json` `notes` (not added to `extra_fixed`) for manual confirmation.

| Board | Tier | Ref | Footprint (`fpid`) | Value | Max Overhang (mm) | BBox Source | Review Hint |
| --- | :---: | :---: | --- | --- | ---: | :---: | --- |
| `kitspace_OpenSpritzer_1.3` | Small | `Noname_13` | `Maxime:maxi_DPDT_Angled` | `DPDT switch` | +6.12 | `F.CrtYd` | Edge switch/button (check if mechanical edge access) |
| `kitspace_OpenSpritzer_1.3` | Small | `Noname_17` | `Modules:Arduino_Nano_WithMountingHoles` | `Arduino Nano v3.0` | +4.88 | `F.CrtYd` | Review visually (possible edge-mounted part or courtyard protrusion) |
| `kitspace_OpenSpritzer_1.3` | Small | `Noname_16` | `Maxime:BarrelJack_Horizontal_maxime` | `24V in` | +3.96 | `F.CrtYd` | Connector/port/holder (likely intentional edge overhang) |
| `data-manager_data-manager` | Medium | `U1` | `RF_Module:ESP32-WROOM-32` | `ESP32-WROOM-32D` | +10.95 | `F.CrtYd` | RF/antenna module (likely intentional overhang) |

## 4. High-Fanout Nets (`>25` Pins)

| Board | Tier | Layers | Net Name | Pin Count | Share of Board Pins |
| --- | :---: | :---: | --- | ---: | ---: |
| `kitspace_flypi_v2` | Medium | 2L | `GND` | 35 | 28.0% |
| `ChirpHardware_chirp` | Medium | 4L | `GND` | 34 | 25.2% |
| `linklayer_contact` | Medium | 2L | `GND` | 30 | 27.0% |
| `a123-battery-integration_BCM` | Large | 4L | `GND` | 58 | 25.9% |
| `Electronics-MainBoard_MainBoard` | Large | 2L | `GND` | 87 | 22.8% |

## 5. Anomalies & Risk Flags

- **[INFO] `data-manager_data-manager` high baseline `Human-Orig` routing DRC**: `11` errors (`{'courtyards_overlap': 8, 'hole_clearance': 1, 'npth_inside_courtyard': 2}`); use ΔDRC vs `Human-Orig` when evaluating placements.

## 6. Per-Board Routing DRC Breakdown Reference

- **`dustbox_Dustbox`**: `Human-Orig` routing DRC = `{'annular_width': 5}` | `Human-FR` routing DRC = `{'annular_width': 5}` | auto-fixed OOB (0) = none
- **`kicad-workshop_fancyboard`**: `Human-Orig` routing DRC = `{}` | `Human-FR` routing DRC = `{}` | auto-fixed OOB (1) = `P1` (+1.46mm)
- **`kitspace_OpenSpritzer_1.3`**: `Human-Orig` routing DRC = `{'annular_width': 3, 'copper_edge_clearance': 1, 'courtyards_overlap': 2}` | `Human-FR` routing DRC = `{'annular_width': 3, 'copper_edge_clearance': 1, 'courtyards_overlap': 2}` | auto-fixed OOB (0) = none
- **`kitspace_flypi_v2`**: `Human-Orig` routing DRC = `{}` | `Human-FR` routing DRC = `{}` | auto-fixed OOB (0) = none
- **`data-manager_data-manager`**: `Human-Orig` routing DRC = `{'courtyards_overlap': 8, 'hole_clearance': 1, 'npth_inside_courtyard': 2}` | `Human-FR` routing DRC = `{'copper_edge_clearance': 3, 'courtyards_overlap': 8, 'npth_inside_courtyard': 2}` | auto-fixed OOB (7) = `J2` (+2.12mm), `J4` (+1.88mm), `J5` (+1.88mm), `J3` (+0.90mm), `H1` (+0.20mm), `H2` (+0.20mm), `H4` (+0.20mm)
- **`ChirpHardware_chirp`**: `Human-Orig` routing DRC = `{}` | `Human-FR` routing DRC = `{}` | auto-fixed OOB (0) = none
- **`linklayer_contact`**: `Human-Orig` routing DRC = `{'annular_width': 2}` | `Human-FR` routing DRC = `{'annular_width': 2, 'copper_edge_clearance': 3}` | auto-fixed OOB (0) = none
- **`led_array_atmega8_led_array`**: `Human-Orig` routing DRC = `{}` | `Human-FR` routing DRC = `{}` | auto-fixed OOB (1) = `J1` (+0.26mm)
- **`a123-battery-integration_BCM`**: `Human-Orig` routing DRC = `{}` | `Human-FR` routing DRC = `{}` | auto-fixed OOB (0) = none
- **`Electronics-MainBoard_MainBoard`**: `Human-Orig` routing DRC = `{'courtyards_overlap': 5}` | `Human-FR` routing DRC = `{'courtyards_overlap': 5}` | auto-fixed OOB (0) = none
