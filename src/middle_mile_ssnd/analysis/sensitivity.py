"""Sensitivity analysis, LP Strong-Forcing ablation, and 30-node scalability benchmark."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

from middle_mile_ssnd.analysis.kpis import compute_kpis
from middle_mile_ssnd.etl.build_instance import (
    build_core_20_instance,
    build_extended_30_instance,
    summarize_instance,
)
from middle_mile_ssnd.etl.config import OUTPUTS_DIR
from middle_mile_ssnd.model.ssnd_milp import SolverOptions, solve_ssnd_exact
from middle_mile_ssnd.scalability.column_generation import solve_path_based_column_generation
from middle_mile_ssnd.scalability.decomposition import (
    DecompositionConfig,
    solve_ssnd_dss_fix_and_optimize,
)


def run_lp_strong_forcing_ablation(time_limit_sec: float = 120.0) -> dict[str, Any]:
    """Compare LP relaxation lower bound WITHOUT vs. WITH Strong Forcing inequalities."""
    inst = build_core_20_instance()

    sol_lp_weak, _ = solve_ssnd_exact(
        inst,
        SolverOptions(
            use_strong_forcing=False,
            relax_integrality=True,
            time_limit_sec=time_limit_sec,
        ),
    )
    sol_lp_strong, _ = solve_ssnd_exact(
        inst,
        SolverOptions(
            use_strong_forcing=True,
            relax_integrality=True,
            time_limit_sec=time_limit_sec,
        ),
    )

    # Also test exact cold-start MILP (45s budget) to demonstrate strong-forcing impact on dual bound
    sol_milp_weak, _ = solve_ssnd_exact(
        inst,
        SolverOptions(
            use_strong_forcing=False,
            relax_integrality=False,
            time_limit_sec=45.0,
            mip_rel_gap=0.01,
        ),
    )
    sol_milp_strong, _ = solve_ssnd_exact(
        inst,
        SolverOptions(
            use_strong_forcing=True,
            relax_integrality=False,
            time_limit_sec=45.0,
            mip_rel_gap=0.01,
        ),
    )

    # Use a fast DSS-FO integer incumbent as reference integer optimum for exact root integrality gap
    sol_ref_fo, _ = solve_ssnd_dss_fix_and_optimize(
        inst,
        config=DecompositionConfig(
            dss_iterations=6,
            warmstart_time_limit_sec=15.0,
            fo_window_slots=4,
            fo_stride_slots=2,
            fo_passes=1,
            fo_subproblem_time_limit_sec=6.0,
            hub_fo_time_limit_sec=10.0,
            total_time_budget_sec=45.0,
        ),
        lower_bound_ref=sol_milp_strong.lower_bound,
    )
    best_int = min(sol_milp_weak.objective_value, sol_milp_strong.objective_value, sol_ref_fo.objective_value)
    weak_gap = (best_int - sol_lp_weak.objective_value) / max(1e-9, best_int) * 100.0
    strong_gap = (best_int - sol_lp_strong.objective_value) / max(1e-9, best_int) * 100.0
    gap_closed_pct = (
        (sol_lp_strong.objective_value - sol_lp_weak.objective_value)
        / max(1e-9, best_int - sol_lp_weak.objective_value)
        * 100.0
    )

    return {
        "lp_weak_usd": sol_lp_weak.objective_value,
        "lp_weak_time_sec": sol_lp_weak.solve_time_sec,
        "lp_strong_usd": sol_lp_strong.objective_value,
        "lp_strong_time_sec": sol_lp_strong.solve_time_sec,
        "lp_bound_improvement_usd": round(sol_lp_strong.objective_value - sol_lp_weak.objective_value, 2),
        "lp_bound_improvement_pct": round(
            (sol_lp_strong.objective_value - sol_lp_weak.objective_value)
            / max(1e-9, sol_lp_weak.objective_value)
            * 100.0,
            2,
        ),
        "reference_integer_obj_usd": round(best_int, 2),
        "root_integrality_gap_weak_pct": round(weak_gap, 2),
        "root_integrality_gap_strong_pct": round(strong_gap, 2),
        "integrality_gap_closed_pct": round(gap_closed_pct, 2),
        "milp_weak_60s": {
            "obj_usd": sol_milp_weak.objective_value,
            "lb_usd": sol_milp_weak.lower_bound,
            "mip_gap_pct": sol_milp_weak.mip_gap_pct,
            "time_sec": sol_milp_weak.solve_time_sec,
            "status": sol_milp_weak.status,
        },
        "milp_strong_60s": {
            "obj_usd": sol_milp_strong.objective_value,
            "lb_usd": sol_milp_strong.lower_bound,
            "mip_gap_pct": sol_milp_strong.mip_gap_pct,
            "time_sec": sol_milp_strong.solve_time_sec,
            "status": sol_milp_strong.status,
        },
    }


def _solve_scenario_exact_warmstarted(
    inst,
    time_limit_sec: float,
    mip_rel_gap: float,
    disabled_hubs: tuple[str, ...] = (),
):
    """Run DSS-FO warm-start followed by exact HiGHS Branch-and-Cut for tight primal & dual bounds."""
    sol_ws, trace_ws = solve_ssnd_dss_fix_and_optimize(
        inst,
        config=DecompositionConfig(
            dss_iterations=6,
            warmstart_time_limit_sec=18.0,
            fo_window_slots=4,
            fo_stride_slots=2,
            fo_passes=2,
            fo_subproblem_time_limit_sec=8.0,
            hub_fo_time_limit_sec=12.0,
            total_time_budget_sec=55.0,
        ),
        disabled_hubs=disabled_hubs,
    )
    sol_exact, _ = solve_ssnd_exact(
        inst,
        SolverOptions(
            use_strong_forcing=True,
            disabled_hubs=disabled_hubs,
            time_limit_sec=time_limit_sec,
            mip_rel_gap=mip_rel_gap,
        ),
        warmstart_sol=sol_ws,
    )
    # Keep best feasible integer incumbent paired with certified global lower bound from HiGHS
    if sol_ws.objective_value < sol_exact.objective_value:
        sol_ws.lower_bound = sol_exact.lower_bound
        sol_ws.mip_gap_pct = round(
            max(0.0, (sol_ws.objective_value - sol_exact.lower_bound) / sol_ws.objective_value * 100.0),
            4,
        )
        sol_ws.solve_time_sec = round(sol_ws.solve_time_sec + sol_exact.solve_time_sec, 3)
        sol_ws.solver_name = "DSS_FO+HiGHS_ExactBound"
        return sol_ws, sol_ws, trace_ws
    return sol_exact, sol_ws, trace_ws


def run_sensitivity_suite(
    milp_time_limit_sec: float = 90.0,
    mip_rel_gap: float = 0.01,
) -> dict[str, Any]:
    """Execute Base + 3 mandatory sensitivity scenarios on the real 20-node US corridor."""
    scenarios: dict[str, dict[str, Any]] = {}

    # 1. Base Case (FAF5 2024 + ATRI 2025)
    print("[SENSITIVITY] Solving Scenario 0: Base Case (20-node US Corridor, 2024 FAF5 + ATRI 2025)...")
    inst_base = build_core_20_instance()
    sol_base, sol_fo_20, trace_fo_20 = _solve_scenario_exact_warmstarted(
        inst_base, time_limit_sec=milp_time_limit_sec, mip_rel_gap=mip_rel_gap
    )
    kpi_base = compute_kpis(inst_base, sol_base)
    assert kpi_base["audit"]["passed"], f"Base solution failed feasibility audit: {kpi_base['audit']}"
    scenarios["base"] = kpi_base
    print(
        f"[SENSITIVITY] Base solved: ${kpi_base['total_cost_usd']:,.2f}/day "
        f"(LB=${kpi_base['lower_bound_usd']:,.2f}, Gap={kpi_base['mip_gap_pct']:.2f}%, "
        f"Hubs={kpi_base['open_hubs']}, LF={kpi_base['load_factor_vol_pct']:.1f}%, "
        f"Direct={kpi_base['direct_injection_pct']:.1f}%, Empty={kpi_base['empty_miles_total_pct']:.1f}%, OTD={kpi_base['otd_cpt_pct']:.2f}%)"
    )

    # Identify critical hub automatically (highest daily pallet throughput in Base)
    hub_vols = {h: info["daily_pallets"] for h, info in kpi_base["hub_metrics"].items()}
    critical_hub = max(hub_vols, key=lambda h: hub_vols[h])
    print(f"[SENSITIVITY] Identified critical hub from Base solution: {critical_hub} ({hub_vols[critical_hub]:.1f} pallets/day)")

    # 2. Peak Season Demand (+20%)
    print("[SENSITIVITY] Solving Scenario 1: Peak Season Demand (+20%)...")
    inst_peak = build_core_20_instance(demand_multiplier=1.20)
    sol_peak, _, _ = _solve_scenario_exact_warmstarted(
        inst_peak, time_limit_sec=milp_time_limit_sec, mip_rel_gap=mip_rel_gap
    )
    kpi_peak = compute_kpis(inst_peak, sol_peak)
    assert kpi_peak["audit"]["passed"], f"Peak solution failed audit: {kpi_peak['audit']}"
    scenarios["demand_plus_20pct"] = kpi_peak
    print(
        f"[SENSITIVITY] Peak (+20%) solved: ${kpi_peak['total_cost_usd']:,.2f}/day "
        f"(Gap={kpi_peak['mip_gap_pct']:.2f}%, Hubs={kpi_peak['open_hubs']}, OTD={kpi_peak['otd_cpt_pct']:.2f}%)"
    )

    # 3. Fuel & Spot Market Shock (+15% Diesel & +15% Spot)
    print("[SENSITIVITY] Solving Scenario 2: Fuel & Spot Shock (+15% Diesel / +15% Spot)...")
    inst_fuel = build_core_20_instance(fuel_multiplier=1.15, spot_multiplier=1.15)
    sol_fuel, _, _ = _solve_scenario_exact_warmstarted(
        inst_fuel, time_limit_sec=milp_time_limit_sec, mip_rel_gap=mip_rel_gap
    )
    kpi_fuel = compute_kpis(inst_fuel, sol_fuel)
    assert kpi_fuel["audit"]["passed"], f"Fuel shock solution failed audit: {kpi_fuel['audit']}"
    scenarios["diesel_spot_plus_15pct"] = kpi_fuel
    print(
        f"[SENSITIVITY] Diesel+Spot (+15%) solved: ${kpi_fuel['total_cost_usd']:,.2f}/day "
        f"(Gap={kpi_fuel['mip_gap_pct']:.2f}%, Hubs={kpi_fuel['open_hubs']}, Spot={kpi_fuel['fleet_mix_loaded_vkm_pct'].get('SPOT_53_ONEWAY', 0):.1f}%)"
    )

    # 4. Critical Hub Disruption (z_{h*} = 0)
    print(f"[SENSITIVITY] Solving Scenario 3: Critical Hub Disruption ({critical_hub} Offline)...")
    sol_disrupt, _, _ = _solve_scenario_exact_warmstarted(
        inst_base,
        time_limit_sec=milp_time_limit_sec,
        mip_rel_gap=mip_rel_gap,
        disabled_hubs=(critical_hub,),
    )
    kpi_disrupt = compute_kpis(inst_base, sol_disrupt)
    kpi_disrupt["disabled_hub"] = critical_hub
    assert kpi_disrupt["audit"]["passed"], f"Disruption solution failed audit: {kpi_disrupt['audit']}"
    scenarios["critical_hub_down"] = kpi_disrupt
    print(
        f"[SENSITIVITY] Disruption ({critical_hub}=0) solved: ${kpi_disrupt['total_cost_usd']:,.2f}/day "
        f"(Gap={kpi_disrupt['mip_gap_pct']:.2f}%, Hubs={kpi_disrupt['open_hubs']}, OTD={kpi_disrupt['otd_cpt_pct']:.2f}%)"
    )

    # Path-Based Column Generation benchmark on 20-node Base
    print("[SENSITIVITY] Running Path-Based Column Generation on 20-node Base...")
    cg_20 = solve_path_based_column_generation(inst_base, max_iterations=40)
    kpi_fo_20 = compute_kpis(inst_base, sol_fo_20)

    return {
        "instance_20_summary": summarize_instance(inst_base),
        "critical_hub": critical_hub,
        "scenarios": scenarios,
        "base_20_matheuristic_benchmark": {
            "exact_obj_usd": sol_base.objective_value,
            "exact_lb_usd": sol_base.lower_bound,
            "exact_time_sec": sol_base.solve_time_sec,
            "dss_fo_obj_usd": sol_fo_20.objective_value,
            "dss_fo_time_sec": trace_fo_20.total_time_sec,
            "dss_fo_gap_vs_exact_pct": round(
                (sol_fo_20.objective_value - sol_base.objective_value)
                / max(1e-9, sol_base.objective_value)
                * 100.0,
                2,
            ),
            "dss_fo_warmstart_obj_usd": trace_fo_20.warmstart_objective,
            "dss_fo_iterations": len(trace_fo_20.fo_iterations),
            "dss_fo_kpis": kpi_fo_20,
            "column_generation": {
                "lp_lower_bound_usd": cg_20.lp_lower_bound,
                "iterations": cg_20.iterations,
                "columns_generated": cg_20.total_columns_generated,
                "arc_based_x_vars": cg_20.arc_based_x_vars,
                "compression_ratio": cg_20.column_compression_ratio,
                "solve_time_sec": cg_20.solve_time_sec,
                "converged": cg_20.converged,
            },
        },
    }


def run_scalability_benchmark_30_nodes(
    exact_time_limit_sec: float = 45.0,
    matheuristic_budget_sec: float = 90.0,
) -> dict[str, Any]:
    """Stress-test scalability on 30 real US FAF5 zones with 1-hour resolution (24 cyclic / 48 unrolled slots)."""
    print("[SCALABILITY] Building large-scale 30-node, dt=1h real US corridor instance...")
    inst_30 = build_extended_30_instance(dt_hours=1)
    summary_30 = summarize_instance(inst_30)
    print(
        f"[SCALABILITY] 30-node instance: {summary_30['commodity_count']} commodities, "
        f"{summary_30['pruned_x_vars']} pruned x vars (vs {summary_30['unpruned_x_vars']} unpruned)"
    )

    # 1. Path-Based Column Generation (LP Lower Bound & Variable Compression)
    print("[SCALABILITY] Running Path-Based Column Generation (Dantzig-Wolfe) on 30-node dt=1h...")
    cg_30 = solve_path_based_column_generation(inst_30, max_iterations=25)

    # 2. Monolithic Exact HiGHS MILP capped at operational budget
    print(f"[SCALABILITY] Running Monolithic Exact HiGHS MILP ({exact_time_limit_sec}s cap)...")
    exact_res: dict[str, Any]
    exact_lb = cg_30.lp_lower_bound
    try:
        sol_exact_30, _ = solve_ssnd_exact(
            inst_30,
            SolverOptions(
                use_strong_forcing=True,
                time_limit_sec=exact_time_limit_sec,
                mip_rel_gap=0.01,
            ),
        )
        kpi_exact_30 = compute_kpis(inst_30, sol_exact_30)
        exact_lb = max(exact_lb, sol_exact_30.lower_bound)
        exact_res = {
            "found_feasible": True,
            "objective_usd": sol_exact_30.objective_value,
            "lower_bound_usd": sol_exact_30.lower_bound,
            "mip_gap_pct": sol_exact_30.mip_gap_pct,
            "solve_time_sec": sol_exact_30.solve_time_sec,
            "status": sol_exact_30.status,
            "open_hubs": sol_exact_30.open_hubs,
            "model_stats": sol_exact_30.model_stats,
            "audit_passed": kpi_exact_30["audit"]["passed"],
        }
    except Exception as exc:
        exact_res = {
            "found_feasible": False,
            "error": str(exc),
            "solve_time_sec": exact_time_limit_sec,
        }

    # 3. Dynamic Slope Scaling + Rolling-Horizon Fix-and-Optimize Matheuristic
    print(f"[SCALABILITY] Running DSS + Rolling-Horizon Fix-and-Optimize ({matheuristic_budget_sec}s budget)...")
    sol_fo_30, trace_fo_30 = solve_ssnd_dss_fix_and_optimize(
        inst_30,
        config=DecompositionConfig(
            dss_iterations=5,
            warmstart_time_limit_sec=20.0,
            fo_window_slots=6,
            fo_stride_slots=4,
            fo_passes=1,
            fo_subproblem_time_limit_sec=10.0,
            hub_fo_time_limit_sec=12.0,
            total_time_budget_sec=matheuristic_budget_sec,
        ),
        lower_bound_ref=exact_lb,
    )
    kpi_fo_30 = compute_kpis(inst_30, sol_fo_30)
    assert kpi_fo_30["audit"]["passed"], f"30-node DSS-FO failed audit: {kpi_fo_30['audit']}"

    return {
        "instance_30_summary": summary_30,
        "column_generation": {
            "lp_lower_bound_usd": cg_30.lp_lower_bound,
            "iterations": cg_30.iterations,
            "columns_generated": cg_30.total_columns_generated,
            "arc_based_x_vars": cg_30.arc_based_x_vars,
            "compression_ratio": cg_30.column_compression_ratio,
            "solve_time_sec": cg_30.solve_time_sec,
            "converged": cg_30.converged,
        },
        "monolithic_exact": exact_res,
        "dss_fix_and_optimize": {
            "objective_usd": sol_fo_30.objective_value,
            "lower_bound_ref_usd": round(exact_lb, 2),
            "gap_vs_ref_lb_pct": sol_fo_30.mip_gap_pct,
            "warmstart_objective_usd": trace_fo_30.warmstart_objective,
            "warmstart_time_sec": trace_fo_30.warmstart_time_sec,
            "dss_active_arc_slots": trace_fo_30.dss_active_arc_slots,
            "fo_iterations": len(trace_fo_30.fo_iterations),
            "solve_time_sec": sol_fo_30.solve_time_sec,
            "open_hubs": sol_fo_30.open_hubs,
            "kpis": kpi_fo_30,
        },
    }


def export_results_tables(full_results: dict[str, Any], out_dir: Path = OUTPUTS_DIR) -> None:
    """Persist structured JSON and CSV comparison tables to outputs/."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "results_summary.json").write_text(
        json.dumps(full_results, indent=2), encoding="utf-8"
    )

    if "sensitivity" in full_results:
        rows = []
        base_cost = full_results["sensitivity"]["scenarios"]["base"]["total_cost_usd"]
        for scen_key, kpi in full_results["sensitivity"]["scenarios"].items():
            rows.append(
                {
                    "scenario": scen_key,
                    "total_cost_usd": kpi["total_cost_usd"],
                    "delta_cost_vs_base_pct": round(
                        (kpi["total_cost_usd"] - base_cost) / max(1e-9, base_cost) * 100.0, 2
                    ),
                    "cost_per_pallet_usd": kpi["cost_per_pallet_usd"],
                    "cost_per_od_ton_km_usd": kpi["cost_per_od_ton_km_usd"],
                    "load_factor_vol_pct": kpi["load_factor_vol_pct"],
                    "load_factor_wt_pct": kpi["load_factor_wt_pct"],
                    "direct_injection_pct": kpi["direct_injection_pct"],
                    "total_multihop_pct": kpi["total_multihop_pct"],
                    "empty_miles_total_pct": kpi["empty_miles_total_pct"],
                    "empty_miles_own_fleet_pct": kpi["empty_miles_own_fleet_pct"],
                    "otd_cpt_pct": kpi["otd_cpt_pct"],
                    "open_hubs": ", ".join(kpi["open_hubs"]),
                    "spot_vkm_pct": kpi["fleet_mix_loaded_vkm_pct"].get("SPOT_53_ONEWAY", 0.0),
                    "mip_gap_pct": kpi["mip_gap_pct"],
                    "solve_time_sec": kpi["solve_time_sec"],
                    "audit_passed": kpi["audit"]["passed"],
                }
            )
        pd.DataFrame(rows).to_csv(out_dir / "sensitivity_comparison.csv", index=False)
