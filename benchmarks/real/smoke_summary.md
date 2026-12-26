# Real PCB End-to-End Smoke Benchmark Summary (Phase 6.4)

- **FreeRouting JAR**: `freerouting-1.7.0.jar` (`--max-passes 50`, `--timeout 180s`)
- **Ours-Short GA Config**: `group=30/50, out=30/100, seed=42, via_penalty=25.0, board_hpwl_weight=5.0`
- **KiCad DRC**: KiCad 10.0 `kicad-cli pcb drc --format json --refill-zones --severity-all`

## Comparison Table (Paths A / B / C)

| Board | Path | Status | Completion | Wire Len (mm) | Vias | Total DRC / Routing DRC | ΔDRC vs Orig (Total / Routing) | Unconnected | OOB Comps (Fixed / Movable) | GA Time (s) | FR Time (s) |
| --- | --- | :---: | ---: | ---: | ---: | :---: | :---: | :---: | :---: | ---: | ---: |
| `kicad-workshop_fancyboard` | **Human-Orig** | `ok` | 100.00% | 521.18 | 8 | 49 / 0 | 0 / 0 (ref) | 0 / 55 | 1 (fix:1, mov:0) | — | — |
| `kicad-workshop_fancyboard` | **Human-FR** | `ok` | 98.18% | 509.12 | 1 | 49 / 0 | +0 / +0 | 1 / 55 | 1 (fix:1, mov:0) | — | 2.55 |
| `kicad-workshop_fancyboard` | **Ours-Short** | `ok` | 96.36% | 742.44 | 6 | 51 / 2 | +2 / +2 | 2 / 55 | 2 (fix:1, mov:1) | 66.05 | 4.68 |
| `data-manager_data-manager` | **Human-Orig** | `ok` | 100.00% | 1349.25 | 50 | 31 / 11 | 0 / 0 (ref) | 0 / 98 | 8 (fix:7, mov:1) | — | — |
| `data-manager_data-manager` | **Human-FR** | `ok` | 100.00% | 1415.20 | 38 | 33 / 13 | +2 / +2 | 0 / 98 | 8 (fix:7, mov:1) | — | 16.42 |
| `data-manager_data-manager` | **Ours-Short** | `ok` | 69.39% | 874.68 | 14 | 48 / 28 | +17 / +17 | 30 / 98 | 11 (fix:7, mov:4) | 41.82 | 11.57 |

## Per-Board Diagnostics & Edge-Connector Notes

### `kicad-workshop_fancyboard` (2L, `48.41 x 30.63 mm`, `17` comps = `3` fixed + `14` movable, `22` nets)

- **Board-edge connectors / headers / overhanging footprints detected**:
  - `P1` (`FIXED`, `Connect:USB_Micro-B`): overhang `+1.46 mm`, min edge gap `-1.46 mm`
  - `P2` (`FIXED`, `Pin_Headers:Pin_Header_Straight_1x08`): overhang `-0.84 mm`, min edge gap `+0.84 mm`
  - `P3` (`FIXED`, `Pin_Headers:Pin_Header_Straight_1x08`): overhang `-0.84 mm`, min edge gap `+0.84 mm`
- **Human-Orig**: routing DRC breakdown = `{}` | fixed OOB (1) = `P1` (+1.46 mm) | movable OOB (0) = none
- **Human-FR**: routing DRC breakdown = `{}` | fixed OOB (1) = `P1` (+1.46 mm) | movable OOB (0) = none
- **Ours-Short**: routing DRC breakdown = `{'copper_edge_clearance': 2}` | fixed OOB (1) = `P1` (+1.46 mm) | movable OOB (1) = `D1` (+1.14 mm)

### `data-manager_data-manager` (2L, `74.15 x 38.15 mm`, `36` comps = `9` fixed + `27` movable, `39` nets)

- **Board-edge connectors / headers / overhanging footprints detected**:
  - `H1` (`FIXED`, `MountingHole:MountingHole_3mm`): overhang `+0.20 mm`, min edge gap `-0.20 mm`
  - `H2` (`FIXED`, `MountingHole:MountingHole_3mm`): overhang `+0.20 mm`, min edge gap `-0.20 mm`
  - `H3` (`FIXED`, `MountingHole:MountingHole_3mm`): overhang `-2.80 mm`, min edge gap `+2.80 mm`
  - `H4` (`FIXED`, `MountingHole:MountingHole_3mm`): overhang `+0.20 mm`, min edge gap `-0.20 mm`
  - `J1` (`FIXED`, `Connector_Card:microSD_HC_Hirose_DM3D-SF`): overhang `-0.77 mm`, min edge gap `+0.77 mm`
  - `J2` (`FIXED`, `LibreSolar:RJ12_RJ25_6P6C_Amphenol_54601`): overhang `+2.12 mm`, min edge gap `-2.12 mm`
  - `J3` (`FIXED`, `LibreSolar:USB_Micro-B_10103594-0001LF`): overhang `+0.90 mm`, min edge gap `-0.90 mm`
  - `J4` (`FIXED`, `LibreSolar:RJ45_8P8C`): overhang `+1.88 mm`, min edge gap `-1.88 mm`
  - `J5` (`FIXED`, `LibreSolar:RJ45_8P8C`): overhang `+1.88 mm`, min edge gap `-1.88 mm`
  - `U1` (`MOVABLE`, `RF_Module:ESP32-WROOM-32`): overhang `+10.95 mm`, min edge gap `-10.95 mm`
- **Human-Orig**: routing DRC breakdown = `{'courtyards_overlap': 8, 'hole_clearance': 1, 'npth_inside_courtyard': 2}` | fixed OOB (7) = `H1` (+0.20 mm), `H2` (+0.20 mm), `H4` (+0.20 mm), `J2` (+2.12 mm), `J3` (+0.90 mm), `J4` (+1.88 mm), `J5` (+1.88 mm) | movable OOB (1) = `U1` (+10.95 mm)
- **Human-FR**: routing DRC breakdown = `{'copper_edge_clearance': 3, 'courtyards_overlap': 8, 'npth_inside_courtyard': 2}` | fixed OOB (7) = `H1` (+0.20 mm), `H2` (+0.20 mm), `H4` (+0.20 mm), `J2` (+2.12 mm), `J3` (+0.90 mm), `J4` (+1.88 mm), `J5` (+1.88 mm) | movable OOB (1) = `U1` (+10.95 mm)
- **Ours-Short**: routing DRC breakdown = `{'copper_edge_clearance': 22, 'courtyards_overlap': 4, 'npth_inside_courtyard': 2}` | fixed OOB (7) = `H1` (+0.20 mm), `H2` (+0.20 mm), `H4` (+0.20 mm), `J2` (+2.12 mm), `J3` (+0.90 mm), `J4` (+1.88 mm), `J5` (+1.88 mm) | movable OOB (4) = `C6` (+17.79 mm), `U1` (+31.25 mm), `U4` (+12.94 mm), `U5` (+2.66 mm)

