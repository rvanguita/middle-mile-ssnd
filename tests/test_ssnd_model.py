"""Automated tests for SSND MILP mathematical invariants, Strong Forcing, CG, and DSS-FO."""

from __future__ import annotations

import pytest

from middle_mile_ssnd.analysis.kpis import audit_solution, compute_kpis
from middle_mile_ssnd.etl.build_instance import SSNDInstance, build_core_20_instance
from middle_mile_ssnd.etl.config import CORE_20_NODES
from middle_mile_ssnd.model.ssnd_milp import SolverOptions, solve_ssnd_exact
from middle_mile_ssnd.scalability.column_generation import solve_path_based_column_generation
from middle_mile_ssnd.scalability.decomposition import (
    DecompositionConfig,
    solve_ssnd_dss_fix_and_optimize,
)


def _build_mini_subset_instance() -> SSNDInstance:
    """Create a fast 7-node real-data sub-corridor (2 FCs, 2 Hubs, 3 DSs) for rapid unit tests."""
    full = build_core_20_instance()
    keep_nodes = {"FC_EWR", "FC_CMH", "HUB_MDT", "HUB_PIT", "DS_BOS", "DS_DCA", "DS_DTW"}
    nodes = {k: v for k, v in full.nodes.items() if k in keep_nodes}
    fc_nodes = [n for n in full.fc_nodes if n in keep_nodes]
    hub_nodes = [n for n in full.hub_nodes if n in keep_nodes]
    ds_nodes = [n for n in full.ds_nodes if n in keep_nodes]

    physical_arcs = {
        (i, j): pa for (i, j), pa in full.physical_arcs.items() if i in keep_nodes and j in keep_nodes
    }
    cargo_arcs = [(i, j) for (i, j) in full.cargo_arcs if i in keep_nodes and j in keep_nodes]
    vehicle_arcs = {
        v: [(i, j) for (i, j) in arcs if i in keep_nodes and j in keep_nodes]
        for v, arcs in full.vehicle_arcs.items()
    }
    commodities = {
        cid: c for cid, c in full.commodities.items() if c.orig in keep_nodes and c.dest in keep_nodes
    }

    from middle_mile_ssnd.etl.build_instance import compute_exact_reachability

    hub_sort_slots = {h: full.hub_sort_slots[h] for h in hub_nodes}
    comm_move_arcs = {}
    comm_hold_arcs = {}
    comm_reachable_nodes = {}
    for cid, comm in commodities.items():
        m, h, r = compute_exact_reachability(
            comm, cargo_arcs, physical_arcs, full.vehicles, nodes, hub_sort_slots, full.t_ext
        )
        comm_move_arcs[cid] = m
        comm_hold_arcs[cid] = h
        comm_reachable_nodes[cid] = r

    return SSNDInstance(
        name="mini_real_7",
        dt_hours=full.dt_hours,
        t_cyc=full.t_cyc,
        t_ext=full.t_ext,
        nodes=nodes,
        fc_nodes=fc_nodes,
        hub_nodes=hub_nodes,
        ds_nodes=ds_nodes,
        vehicles=full.vehicles,
        physical_arcs=physical_arcs,
        cargo_arcs=cargo_arcs,
        vehicle_arcs=vehicle_arcs,
        commodities=commodities,
        comm_move_arcs=comm_move_arcs,
        comm_hold_arcs=comm_hold_arcs,
        comm_reachable_nodes=comm_reachable_nodes,
        cargo_var_cost={(i, j): full.cargo_var_cost[(i, j)] for (i, j) in cargo_arcs},
        veh_loaded_cost={
            (v, i, j): c
            for (v, i, j), c in full.veh_loaded_cost.items()
            if i in keep_nodes and j in keep_nodes
        },
        veh_empty_cost={
            (v, i, j): c
            for (v, i, j), c in full.veh_empty_cost.items()
            if i in keep_nodes and j in keep_nodes
        },
        holding_cost_per_slot=full.holding_cost_per_slot,
        hub_slot_cap={h: full.hub_slot_cap[h] for h in hub_nodes},
        hub_daily_cap={h: full.hub_daily_cap[h] for h in hub_nodes},
        hub_sort_slots=hub_sort_slots,
        metadata={
            "node_count": len(nodes),
            "commodity_count": len(commodities),
            "pruned_x_vars": sum(len(v) for v in comm_move_arcs.values()),
        },
    )


def test_exact_milp_feasibility_and_strong_forcing_monotonicity() -> None:
    """Verify exact MILP audit passes and Strong Forcing strictly tightens LP relaxation."""
    inst = _build_mini_subset_instance()

    sol_lp_weak, _ = solve_ssnd_exact(
        inst, SolverOptions(use_strong_forcing=False, relax_integrality=True, time_limit_sec=30.0)
    )
    sol_lp_strong, _ = solve_ssnd_exact(
        inst, SolverOptions(use_strong_forcing=True, relax_integrality=True, time_limit_sec=30.0)
    )
    sol_milp, _ = solve_ssnd_exact(
        inst, SolverOptions(use_strong_forcing=True, relax_integrality=False, time_limit_sec=30.0, mip_rel_gap=0.001)
    )

    assert sol_lp_strong.objective_value >= sol_lp_weak.objective_value - 1e-3
    assert sol_milp.objective_value >= sol_lp_strong.objective_value - 1e-3

    audit = audit_solution(inst, sol_milp)
    assert audit.passed, f"Mini MILP failed independent audit: {audit}"
    assert audit.hos_violations == 0
    assert audit.closed_hub_violations == 0

    kpis = compute_kpis(inst, sol_milp)
    assert 0.0 <= kpis["load_factor_vol_pct"] <= 100.01
    assert 0.0 <= kpis["empty_miles_total_pct"] <= 100.0
    assert abs(kpis["direct_injection_pct"] + kpis["total_multihop_pct"] - 100.0) < 0.2


def test_disabled_hub_enforces_zero_throughput() -> None:
    """Verify disabling a hub via SolverOptions.disabled_hubs prevents any flow or truck touch."""
    inst = _build_mini_subset_instance()
    sol, _ = solve_ssnd_exact(
        inst,
        SolverOptions(disabled_hubs=("HUB_MDT",), time_limit_sec=30.0, mip_rel_gap=0.01),
    )
    assert "HUB_MDT" not in sol.open_hubs
    kpis = compute_kpis(inst, sol)
    assert kpis["audit"]["passed"] is True
    assert kpis["hub_metrics"]["HUB_MDT"]["daily_pallets"] == 0.0


def test_column_generation_matches_weak_lp_lower_bound() -> None:
    """Verify Path-Based Column Generation converges and equals the exact Arc-Based LP bound."""
    inst = _build_mini_subset_instance()
    sol_lp_arc, _ = solve_ssnd_exact(
        inst, SolverOptions(use_strong_forcing=False, relax_integrality=True, time_limit_sec=30.0)
    )
    cg = solve_path_based_column_generation(inst, max_iterations=40)
    assert cg.converged is True
    # Path-Based LP and Arc-Based Weak LP are mathematically identical!
    assert abs(cg.lp_lower_bound - sol_lp_arc.objective_value) < 1.0
    assert cg.total_columns_generated < cg.arc_based_x_vars


def test_dss_rolling_horizon_matheuristic_feasibility() -> None:
    """Verify DSS + Rolling-Horizon Fix-and-Optimize produces a 100% feasible integer solution."""
    inst = _build_mini_subset_instance()
    sol_fo, trace = solve_ssnd_dss_fix_and_optimize(
        inst,
        config=DecompositionConfig(
            dss_iterations=4,
            warmstart_time_limit_sec=10.0,
            fo_window_slots=4,
            fo_stride_slots=4,
            fo_passes=1,
            fo_subproblem_time_limit_sec=8.0,
            hub_fo_time_limit_sec=8.0,
            total_time_budget_sec=35.0,
        ),
    )
    audit = audit_solution(inst, sol_fo)
    assert audit.passed, f"DSS-FO failed audit: {audit}"
    assert sol_fo.objective_value <= trace.warmstart_objective + 1e-2
