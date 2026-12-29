# Middle Mile Scheduled Service Network Design (SSND) — US Real-Data Optimization

End-to-end Operations Research & Logistics Engineering project for **Middle Mile (Linehaul & Hub Consolidation)** network optimization using exclusively real US public datasets:

- **O-D Freight Flows:** BTS / ORNL *Freight Analysis Framework* **FAF5.7.1** (2024 domestic truck tonnage & value density across 12 consolidatable Middle Mile SCTG classes, validated against `FAF5_metadata.xlsx`).
- **Road Network & Travel Times:** **OpenStreetMap / OSRM** asymmetric road distance & duration matrices calibrated for Class 8 heavy-duty trucks (20-node operational corridor + 30-node scalability stress benchmark).
- **Regulatory Compliance:** **FMCSA Hours of Service (49 CFR Part 395)** — 11h driving limit, 14h on-duty window, 30-min break after 8h, 10h mandatory off-duty rest, and team-driver sleeper provisions.
- **Cost Benchmarks:** **ATRI Operational Costs of Trucking (2025 data / 2026 Update)** — exact `$2.336/mile` line-item breakdown.

## Key Empirical Highlights

| Dimension | Measured Result (20-Node US Corridor) |
| :--- | :--- |
| **Base Daily Cost / Unit Cost** | `$225,768.76/day` (`$71.48/pallet` \| `$0.2874/ton-km`) |
| **Operational KPIs (Base)** | `85.9%` Vol. Load Factor \| `74.6%` Direct / `25.4%` Multi-Hop \| `24.6%` Empty Miles \| `99.71%` OTD |
| **Strong Forcing LP Ablation** | `+$12,687/day` (`+7.10%`), closing **23.9%** of root integrality gap |
| **Mathematical Audit** | `0.00e+00` error across all constraints, `0` HOS violations, exact TU integrality (`0.00e+00`) |
| **30-Node ($\Delta t=1\text{h}$) Scalability** | DSS + Rolling-Horizon FO cuts cost **-78.0%** vs. 45s monolithic HiGHS (`$453k` vs. `$2.06M`) |
| **2-Stage SMILP + $\text{CVaR}_{0.85}$** | **VSS = `$23,069/day` (+8.76%)**, **$\Delta\text{CVaR} = -\$106,533/\text{day}$ (-27.59%)**, Worst OTD `91.2% -> 99.3%` |

## Quickstart

```bash
# 1. Install Python 3.12 environment and dependencies
uv sync --python 3.12

# 2. Run automated verification suite (11 tests, offline using cached processed data)
uv run pytest -v

# 3. Reproduce full end-to-end pipeline (re-downloads FAF5.7.1 + OSRM if --etl is passed)
uv run python scripts/run_pipeline.py --all
```

## Documentation & Visual Outputs

- **Full Technical Architecture & Mathematical Formulation (Sections 1–6 in LaTeX):** [docs/TECHNICAL_REPORT.md](docs/TECHNICAL_REPORT.md)
- **Sensitivity Summary Table:** [outputs/sensitivity_comparison.csv](outputs/sensitivity_comparison.csv)
- **Generated Figures (`outputs/figures/`):**
  - `01_network_topology_map.png` — Geographic US corridor map (Base vs. `HUB_PIT` disruption)
  - `02_sensitivity_kpis_dashboard.png` — 4-scenario executive sensitivity dashboard
  - `03_scalability_and_ablation.png` — Strong Forcing LP ablation + 30-node scalability benchmark
  - `04_stochastic_vss_cvar.png` — 2-Stage SMILP + CVaR tail-risk & OTD resilience profile

## Project Structure

```text
├── .github/workflows/ci.yml              # GitHub Actions CI (uv + Python 3.12 + pytest)
├── docs/TECHNICAL_REPORT.md              # Full Sections 1-6 specification, LaTeX math & real results
├── data/processed/                       # Cached real FAF5.7.1 corridor flows & OSRM road matrices
├── outputs/                              # JSON/CSV optimization results & high-DPI PNG figures
├── scripts/run_pipeline.py               # Single-entry CLI orchestrator
├── src/middle_mile_ssnd/
│   ├── etl/                              # Real data ingestion (FAF5.7.1, OSRM, ATRI 2025, HOS, instance builder)
│   ├── model/
│   │   ├── ssnd_milp.py                  # Exact Pyomo + HiGHS space-time SSND MILP (Hoffman-Kruskal TU)
│   │   └── stochastic_ssnd.py            # 2-Stage Stochastic SMILP + Rockafellar-Uryasev CVaR
│   ├── scalability/
│   │   ├── decomposition.py              # Dynamic Slope Scaling + Rolling-Horizon Fix-and-Optimize
│   │   └── column_generation.py          # Path-Based Dantzig-Wolfe Column Generation (DAG SPPRC Pricing)
│   └── analysis/                         # KPIs, feasibility auditor, sensitivity, visualizations, report builder
└── tests/                                # 11 pytest unit & mathematical invariant tests
```
