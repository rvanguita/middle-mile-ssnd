"""Single-entry CLI for the US Middle Mile SSND Optimization Pipeline.

Usage:
    uv run python scripts/run_pipeline.py --all
    uv run python scripts/run_pipeline.py --etl
    uv run python scripts/run_pipeline.py --solve --sensitivity --scalability --report
"""

from __future__ import annotations

import argparse
import json

from middle_mile_ssnd.analysis.report_generator import generate_technical_report
from middle_mile_ssnd.analysis.sensitivity import (
    export_results_tables,
    run_lp_strong_forcing_ablation,
    run_scalability_benchmark_30_nodes,
    run_sensitivity_suite,
)
from middle_mile_ssnd.analysis.visualizations import (
    plot_network_topology_comparison,
    plot_scalability_and_ablation,
    plot_sensitivity_dashboard,
    plot_stochastic_vss_cvar,
)
from middle_mile_ssnd.etl.build_instance import build_core_20_instance
from middle_mile_ssnd.etl.config import OUTPUTS_DIR
from middle_mile_ssnd.etl.download_faf import run_faf_etl
from middle_mile_ssnd.etl.fetch_osrm import run_osrm_etl
from middle_mile_ssnd.model.stochastic_ssnd import run_stochastic_cvar_study
from middle_mile_ssnd.scalability.decomposition import (
    DecompositionConfig,
    solve_ssnd_dss_fix_and_optimize,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="US Middle Mile SSND Optimization Pipeline (FAF5.7.1 + OSRM + ATRI 2025 + FMCSA HOS)"
    )
    parser.add_argument("--all", action="store_true", help="Run all stages end-to-end")
    parser.add_argument("--etl", action="store_true", help="Run FAF5.7.1 + OSRM real-data ETL")
    parser.add_argument("--ablation", action="store_true", help="Run LP Strong Forcing ablation")
    parser.add_argument("--sensitivity", action="store_true", help="Run Base + 3 sensitivity scenarios")
    parser.add_argument("--scalability", action="store_true", help="Run 30-node dt=1h scalability benchmark")
    parser.add_argument("--stochastic", action="store_true", help="Run 2-Stage Stochastic SMILP + CVaR study")
    parser.add_argument("--figures", action="store_true", help="Generate geographic maps & KPI dashboards")
    parser.add_argument("--report", action="store_true", help="Generate docs/TECHNICAL_REPORT.md")
    parser.add_argument("--time-limit", type=float, default=120.0, help="MILP solver time limit (s) per scenario")
    parser.add_argument("--mip-gap", type=float, default=0.008, help="Relative MIP gap tolerance")
    args = parser.parse_args()

    run_etl = args.all or args.etl
    run_ablation = args.all or args.ablation
    run_sens = args.all or args.sensitivity
    run_scal = args.all or args.scalability
    run_stoch = args.all or args.stochastic
    run_figs = args.all or args.figures
    run_rep = args.all or args.report

    if not any((run_etl, run_ablation, run_sens, run_scal, run_stoch, run_figs, run_rep)):
        parser.print_help()
        return

    if run_etl:
        print("=== STAGE 1: REAL PUBLIC DATA ETL (FAF5.7.1 + OSRM) ===")
        run_faf_etl()
        run_osrm_etl()

    summary_file = OUTPUTS_DIR / "results_summary.json"
    results: dict = (
        json.loads(summary_file.read_text(encoding="utf-8"))
        if summary_file.exists()
        else {}
    )

    if run_ablation:
        print("\n=== STAGE 2: LP STRONG FORCING ABLATION ===")
        results["ablation"] = run_lp_strong_forcing_ablation(time_limit_sec=args.time_limit)
        export_results_tables(results)

    if run_sens:
        print("\n=== STAGE 3: EXACT MILP BASE & SENSITIVITY SCENARIOS ===")
        results["sensitivity"] = run_sensitivity_suite(
            milp_time_limit_sec=args.time_limit,
            mip_rel_gap=args.mip_gap,
        )
        export_results_tables(results)

    if run_scal:
        print("\n=== STAGE 4: 30-NODE (dt=1h) SCALABILITY BENCHMARK ===")
        results["scalability"] = run_scalability_benchmark_30_nodes(
            exact_time_limit_sec=45.0,
            matheuristic_budget_sec=90.0,
        )
        export_results_tables(results)

    if run_stoch:
        print("\n=== STAGE 5: 2-STAGE STOCHASTIC SMILP + CVaR STUDY ===")
        results["stochastic"] = run_stochastic_cvar_study(time_limit_sec=55.0)
        export_results_tables(results)

    if run_figs:
        print("\n=== STAGE 6: GEOGRAPHIC MAPS & ANALYTICS FIGURES ===")
        inst_20 = build_core_20_instance()
        crit_hub = results.get("sensitivity", {}).get("critical_hub", "HUB_PIT")
        fast_cfg = DecompositionConfig(
            dss_iterations=6,
            warmstart_time_limit_sec=15.0,
            fo_window_slots=4,
            fo_stride_slots=2,
            fo_passes=1,
            fo_subproblem_time_limit_sec=6.0,
            hub_fo_time_limit_sec=10.0,
            total_time_budget_sec=40.0,
        )
        sol_base_map, _ = solve_ssnd_dss_fix_and_optimize(inst_20, config=fast_cfg)
        sol_disrupt_map, _ = solve_ssnd_dss_fix_and_optimize(
            inst_20, config=fast_cfg, disabled_hubs=(crit_hub,)
        )
        f1 = plot_network_topology_comparison(inst_20, sol_base_map, sol_disrupt_map, crit_hub)
        print(f"[FIGURES] Saved {f1}")
        if "sensitivity" in results:
            f2 = plot_sensitivity_dashboard(results)
            print(f"[FIGURES] Saved {f2}")
        if "ablation" in results and "scalability" in results:
            f3 = plot_scalability_and_ablation(results)
            print(f"[FIGURES] Saved {f3}")
        if "stochastic" in results:
            f4 = plot_stochastic_vss_cvar(results["stochastic"])
            print(f"[FIGURES] Saved {f4}")

    if run_rep:
        print("\n=== STAGE 7: TECHNICAL REPORT GENERATION ===")
        generate_technical_report(results)

    print("\nPipeline finished successfully.")


if __name__ == "__main__":
    main()
