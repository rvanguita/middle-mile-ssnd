"""Scalability Matheuristic: Dynamic Slope Scaling + Rolling-Horizon Fix-and-Optimize (DSS-FO).

Designed for large-scale SSND instances (e.g., 30+ nodes, 1h time resolution) where
monolithic exact branch-and-bound fails to converge within operational runtime windows.

Algorithmic architecture:
1. Phase 1 — Dynamic Slope Scaling (Crainic, Gendron & Hernu 2004):
   Iteratively linearizes vehicle fixed dispatch costs into per-pallet arc slopes,
   solving fast continuous multicommodity flow LPs to identify sparse high-value
   corridors and hub subsets.
2. Phase 1b — Restricted Support Warm-Start MILP:
   Solves a compact MILP restricted to the discovered active corridor support to
   guarantee a 100% feasible integer incumbent of the full original model.
3. Phase 2 — Rolling-Horizon Time-Window Fix-and-Optimize (FO):
   Sweeps overlapping periodic time windows over the FULL unrestricted MILP, freeing
   only integer variables inside the active time window (fixing outside windows to the
   incumbent), monotonically improving total cost while maintaining full feasibility.
4. Phase 2b — Hub Neighborhood Fix-and-Optimize:
   Refines strategic hub open/close decisions and hub-incident linehauls.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any

import pyomo.environ as pyo
from pyomo.contrib.appsi.solvers import Highs

from middle_mile_ssnd.etl.build_instance import SSNDInstance
from middle_mile_ssnd.model.ssnd_milp import (
    SSNDSolution,
    SolverOptions,
    build_ssnd_pyomo_model,
    extract_solution,
)


@dataclass
class DecompositionConfig:
    """Hyperparameters for the DSS + Rolling-Horizon Fix-and-Optimize matheuristic."""

    dss_iterations: int = 6
    dss_damping: float = 0.65
    warmstart_time_limit_sec: float = 20.0
    fo_window_slots: int = 4
    fo_stride_slots: int = 2
    fo_passes: int = 2
    fo_subproblem_time_limit_sec: float = 12.0
    fo_subproblem_mip_gap: float = 0.01
    hub_fo_time_limit_sec: float = 15.0
    total_time_budget_sec: float = 120.0
    threads: int = 4


@dataclass
class DecompositionTrace:
    """Diagnostic trace recording convergence across DSS and Fix-and-Optimize phases."""

    dss_objective_history: list[float] = field(default_factory=list)
    dss_active_arc_slots: int = 0
    warmstart_objective: float = float("nan")
    warmstart_time_sec: float = 0.0
    fo_iterations: list[dict[str, Any]] = field(default_factory=list)
    total_time_sec: float = 0.0


def _solve_dss_linear_subproblem(
    inst: SSNDInstance,
    arc_slopes: dict[tuple[str, str, int], float],
    hub_slopes: dict[str, float],
    threads: int = 4,
) -> tuple[float, dict[tuple[str, str, int], float], dict[str, float]]:
    """Solve one pure-LP multicommodity flow iteration with linearized fixed-charge slopes."""
    m = pyo.ConcreteModel(name="DSS_LP")
    t_cyc = inst.t_cyc
    hub_set = set(inst.hub_nodes)

    x_index: list[tuple[str, str, str, int, int]] = []
    h_index: list[tuple[str, str, int]] = []
    x_by_arc_slot: dict[tuple[str, str, int], list[tuple[str, str, str, int, int]]] = {}
    x_out: dict[tuple[str, str, int], list[tuple[str, str, str, int, int]]] = {}
    x_in: dict[tuple[str, str, int], list[tuple[str, str, str, int, int]]] = {}
    x_hub_all: dict[str, list[tuple[str, str, str, int, int]]] = {h: [] for h in inst.hub_nodes}
    x_hub_slot: dict[tuple[str, int], list[tuple[str, str, str, int, int]]] = {}
    x_late: dict[str, list[tuple[str, str, str, int, int]]] = {k: [] for k in inst.commodities}
    x_ontime: dict[str, list[tuple[str, str, str, int, int]]] = {k: [] for k in inst.commodities}
    h_sets: dict[str, set[tuple[str, int]]] = {}

    for cid, comm in inst.commodities.items():
        h_sets[cid] = set(inst.comm_hold_arcs[cid])
        for (i, t) in inst.comm_hold_arcs[cid]:
            h_index.append((cid, i, t))
        for (i, j, td, ta) in inst.comm_move_arcs[cid]:
            key = (cid, i, j, td, ta)
            x_index.append(key)
            tau = td % t_cyc
            x_by_arc_slot.setdefault((i, j, tau), []).append(key)
            x_out.setdefault((cid, i, td), []).append(key)
            x_in.setdefault((cid, j, ta), []).append(key)
            if j in hub_set:
                tau_dock = (ta - inst.hub_sort_slots[j]) % t_cyc
                x_hub_slot.setdefault((j, tau_dock), []).append(key)
                x_hub_all[j].append(key)
            if j == comm.dest:
                if ta <= comm.cpt_slot:
                    x_ontime[cid].append(key)
                else:
                    x_late[cid].append(key)

    m.x = pyo.Var(x_index, domain=pyo.NonNegativeReals)
    m.h = pyo.Var(h_index, domain=pyo.NonNegativeReals)
    m.late = pyo.Var(list(inst.commodities.keys()), domain=pyo.NonNegativeReals)
    m.unmet = pyo.Var(list(inst.commodities.keys()), domain=pyo.NonNegativeReals)

    obj_expr = (
        sum(
            (
                arc_slopes[(i, j, td % t_cyc)]
                + (hub_slopes[j] if j in hub_set else 0.0)
            )
            * m.x[cid, i, j, td, ta]
            for (cid, i, j, td, ta) in x_index
        )
        + sum(inst.holding_cost_per_slot * m.h[k] for k in h_index)
        + sum(
            comm.late_penalty * m.late[cid] + comm.unmet_penalty * m.unmet[cid]
            for cid, comm in inst.commodities.items()
        )
    )
    m.obj = pyo.Objective(expr=obj_expr, sense=pyo.minimize)

    m.cons = pyo.ConstraintList()
    for cid, comm in inst.commodities.items():
        orig_s = (comm.orig, comm.release_slot)
        out_o = sum(m.x[k] for k in x_out.get((cid, comm.orig, comm.release_slot), []))
        hold_o = m.h[cid, comm.orig, comm.release_slot] if orig_s in h_sets[cid] else 0.0
        m.cons.add(out_o + hold_o + m.unmet[cid] == comm.demand_pallets)

        for (ni, t) in sorted(inst.comm_reachable_nodes[cid]):
            if (ni, t) == orig_s or ni == comm.dest:
                continue
            in_f = sum(m.x[k] for k in x_in.get((cid, ni, t), []))
            h_in = m.h[cid, ni, t - 1] if (ni, t - 1) in h_sets[cid] else 0.0
            out_f = sum(m.x[k] for k in x_out.get((cid, ni, t), []))
            h_out = m.h[cid, ni, t] if (ni, t) in h_sets[cid] else 0.0
            m.cons.add(in_f + h_in == out_f + h_out)

        m.cons.add(m.late[cid] == sum(m.x[k] for k in x_late[cid]))
        m.cons.add(
            sum(m.x[k] for k in x_ontime[cid]) + m.late[cid] + m.unmet[cid] == comm.demand_pallets
        )

    for h in inst.hub_nodes:
        if x_hub_all[h]:
            m.cons.add(sum(m.x[k] for k in x_hub_all[h]) <= inst.hub_daily_cap[h])
        for tau in range(t_cyc):
            if (h, tau) in x_hub_slot:
                m.cons.add(sum(m.x[k] for k in x_hub_slot[(h, tau)]) <= inst.hub_slot_cap[h])

    solver = Highs()
    solver.solve(m)

    arc_flows: dict[tuple[str, str, int], float] = {}
    for key, x_keys in x_by_arc_slot.items():
        arc_flows[key] = sum(float(pyo.value(m.x[k])) for k in x_keys)

    hub_flows: dict[str, float] = {
        h: sum(float(pyo.value(m.x[k])) for k in x_hub_all[h]) for h in inst.hub_nodes
    }
    return float(pyo.value(m.obj)), arc_flows, hub_flows


def solve_ssnd_dss_fix_and_optimize(
    inst: SSNDInstance,
    config: DecompositionConfig | None = None,
    lower_bound_ref: float = float("nan"),
    disabled_hubs: tuple[str, ...] = (),
) -> tuple[SSNDSolution, DecompositionTrace]:
    """Solve large-scale SSND via Dynamic Slope Scaling + Rolling-Horizon Fix-and-Optimize."""
    cfg = config or DecompositionConfig()
    trace = DecompositionTrace()
    t_start = time.perf_counter()
    t_cyc = inst.t_cyc

    # Reference full-load unit cost per physical cargo arc
    ref_cap = inst.vehicles["OWN_53_SOLO"].cap_pallets
    base_arc_fixed: dict[tuple[str, str], float] = {}
    for (i, j) in inst.cargo_arcs:
        pa = inst.physical_arcs[(i, j)]
        if pa.solo_feasible and ("OWN_53_SOLO", i, j) in inst.veh_loaded_cost:
            # Include ~20% empty-repositioning amortized surcharge in DSS slope estimate
            base_arc_fixed[(i, j)] = inst.veh_loaded_cost[("OWN_53_SOLO", i, j)] * 1.22
        elif ("OWN_53_TEAM", i, j) in inst.veh_loaded_cost:
            base_arc_fixed[(i, j)] = inst.veh_loaded_cost[("OWN_53_TEAM", i, j)] * 1.18
        else:
            base_arc_fixed[(i, j)] = 2500.0

    arc_slopes: dict[tuple[str, str, int], float] = {
        (i, j, tau): inst.cargo_var_cost[(i, j)] + base_arc_fixed[(i, j)] / ref_cap
        for (i, j) in inst.cargo_arcs
        for tau in range(t_cyc)
    }
    hub_slopes: dict[str, float] = {
        h: (
            1e6
            if h in disabled_hubs
            else inst.nodes[h].sort_cost_per_pallet
            + inst.nodes[h].fixed_daily_cost / max(1.0, inst.hub_daily_cap[h] * 0.5)
        )
        for h in inst.hub_nodes
    }

    # -----------------------------------------------------------------------
    # Phase 1: Dynamic Slope Scaling (linearized fixed-charge iterations)
    # -----------------------------------------------------------------------
    active_arc_slots: set[tuple[str, str, int]] = set()
    active_phys_arcs: set[tuple[str, str]] = set()
    active_hubs: set[str] = set()

    for _it in range(cfg.dss_iterations):
        lp_obj, arc_flows, hub_flows = _solve_dss_linear_subproblem(
            inst, arc_slopes, hub_slopes, threads=cfg.threads
        )
        trace.dss_objective_history.append(round(lp_obj, 2))

        for (i, j, tau), flow in arc_flows.items():
            if flow > 1e-4:
                active_arc_slots.add((i, j, tau))
                active_phys_arcs.add((i, j))
                # Exact integer-truck effective slope from current flow
                trucks_needed = math.ceil(flow / ref_cap)
                eff_slope = inst.cargo_var_cost[(i, j)] + (base_arc_fixed[(i, j)] * trucks_needed) / flow
                arc_slopes[(i, j, tau)] = (
                    cfg.dss_damping * eff_slope + (1.0 - cfg.dss_damping) * arc_slopes[(i, j, tau)]
                )
            else:
                # Slightly raise zero-flow arc slope to encourage consolidation onto active lanes
                arc_slopes[(i, j, tau)] = min(
                    inst.cargo_var_cost[(i, j)] + base_arc_fixed[(i, j)],
                    arc_slopes[(i, j, tau)] * 1.15,
                )

        for h, hflow in hub_flows.items():
            if hflow > 1e-4:
                active_hubs.add(h)
                eff_h = inst.nodes[h].sort_cost_per_pallet + inst.nodes[h].fixed_daily_cost / hflow
                hub_slopes[h] = cfg.dss_damping * eff_h + (1.0 - cfg.dss_damping) * hub_slopes[h]

    trace.dss_active_arc_slots = len(active_arc_slots)

    # -----------------------------------------------------------------------
    # Phase 1b: Build full Pyomo MILP once, solve Restricted Warm-Start
    # -----------------------------------------------------------------------
    model = build_ssnd_pyomo_model(
        inst,
        SolverOptions(
            use_strong_forcing=True,
            relax_integrality=False,
            disabled_hubs=disabled_hubs,
            threads=cfg.threads,
        ),
    )
    idx = model._ssnd_indices

    # Restrict loaded arcs to DSS-discovered active corridors + adjacent ±1 slots for flexibility
    expanded_active_slots: set[tuple[str, str, int]] = set()
    for (i, j, tau) in active_arc_slots:
        expanded_active_slots.add((i, j, tau))
        expanded_active_slots.add((i, j, (tau - 1) % t_cyc))
        expanded_active_slots.add((i, j, (tau + 1) % t_cyc))

    # Fix non-active loaded arcs to 0 during warm-start ONLY
    ws_fixed_keys: list[tuple[str, str, str, int]] = []
    for key in idx["loaded_index"]:
        v, i, j, tau = key
        if (i, j, tau) not in expanded_active_slots:
            model.y[key].fix(0)
            ws_fixed_keys.append(key)

    solver = Highs()
    solver.config.time_limit = cfg.warmstart_time_limit_sec
    solver.config.mip_gap = 0.02
    solver.config.load_solution = False
    solver.highs_options["mip_find_analytic_centre"] = False
    solver.highs_options["random_seed"] = 42

    t_ws = time.perf_counter()
    res_ws = solver.solve(model)
    trace.warmstart_time_sec = round(time.perf_counter() - t_ws, 3)

    if res_ws.best_feasible_objective is None:
        # Fallback: unfix all loaded arcs and solve short warm-start on full model
        for key in ws_fixed_keys:
            model.y[key].unfix()
        res_ws = solver.solve(model)
        if res_ws.best_feasible_objective is None:
            raise RuntimeError(f"DSS-FO warmstart failed on {inst.name}: {res_ws.termination_condition}")
    res_ws.solution_loader.load_vars()

    incumbent_obj = float(pyo.value(model.total_cost))
    trace.warmstart_objective = round(incumbent_obj, 2)

    # Capture current incumbent integer values
    def snapshot_integers() -> tuple[dict[str, float], dict[Any, float], dict[Any, float]]:
        z_snap = {h: round(float(pyo.value(model.z[h]))) for h in inst.hub_nodes}
        y_snap = {k: round(float(pyo.value(model.y[k]))) for k in idx["loaded_index"]}
        e_snap = {k: round(float(pyo.value(model.e[k]))) for k in idx["empty_index"]}
        return z_snap, y_snap, e_snap

    def apply_warmstart(
        z_snap: dict[str, float], y_snap: dict[Any, float], e_snap: dict[Any, float]
    ) -> None:
        for h, val in z_snap.items():
            model.z[h].set_value(val)
        for k, val in y_snap.items():
            model.y[k].set_value(val)
        for k, val in e_snap.items():
            model.e[k].set_value(val)

    z_inc, y_inc, e_inc = snapshot_integers()

    # Unfix everything before rolling-horizon Fix-and-Optimize
    for key in ws_fixed_keys:
        model.y[key].unfix()

    # -----------------------------------------------------------------------
    # Phase 2: Rolling-Horizon Time-Window Fix-and-Optimize (Full Model)
    # -----------------------------------------------------------------------
    w = min(cfg.fo_window_slots, t_cyc)
    stride = max(1, min(cfg.fo_stride_slots, w))

    for pass_idx in range(cfg.fo_passes):
        pass_improved = False
        for start_tau in range(0, t_cyc, stride):
            elapsed = time.perf_counter() - t_start
            if elapsed >= cfg.total_time_budget_sec:
                break

            window = {(start_tau + d) % t_cyc for d in range(w)}
            apply_warmstart(z_inc, y_inc, e_inc)

            # Fix hubs to incumbent during time-window pass; free y inside window
            # (empty e and holding g stay free continuous-TU so rebalancing adapts optimally!)
            for h in inst.hub_nodes:
                model.z[h].fix(z_inc[h])

            for k in idx["loaded_index"]:
                if k[3] in window:
                    model.y[k].unfix()
                else:
                    model.y[k].fix(y_inc[k])

            rem_budget = max(3.0, cfg.total_time_budget_sec - (time.perf_counter() - t_start))
            fo_solver = Highs()
            fo_solver.config.time_limit = min(cfg.fo_subproblem_time_limit_sec, rem_budget)
            fo_solver.config.mip_gap = cfg.fo_subproblem_mip_gap
            fo_solver.config.warmstart = True
            fo_solver.config.load_solution = False
            fo_solver.highs_options["mip_find_analytic_centre"] = False
            fo_solver.highs_options["random_seed"] = 42 + pass_idx * 100 + start_tau

            t_sub = time.perf_counter()
            res_sub = fo_solver.solve(model)
            sub_sec = time.perf_counter() - t_sub

            if res_sub.best_feasible_objective is not None:
                res_sub.solution_loader.load_vars()
                cand_obj = float(pyo.value(model.total_cost))
                if cand_obj < incumbent_obj - 1e-3:
                    incumbent_obj = cand_obj
                    z_inc, y_inc, e_inc = snapshot_integers()
                    pass_improved = True

                trace.fo_iterations.append(
                    {
                        "phase": f"time_window_pass_{pass_idx + 1}",
                        "window_slots": sorted(window),
                        "objective_usd": round(incumbent_obj, 2),
                        "subproblem_sec": round(sub_sec, 3),
                    }
                )

        # Phase 2b: Hub-Selection Neighborhood Fix-and-Optimize after each time pass
        rem_budget = cfg.total_time_budget_sec - (time.perf_counter() - t_start)
        if rem_budget >= 4.0:
            apply_warmstart(z_inc, y_inc, e_inc)
            hub_set = set(inst.hub_nodes)
            for h in inst.hub_nodes:
                if h in disabled_hubs:
                    model.z[h].fix(0.0)
                else:
                    model.z[h].unfix()
            # Keep non-hub direct loaded arcs fixed to incumbent; free all hub-incident arcs
            for k in idx["loaded_index"]:
                _v, i, j, _tau = k
                if i in hub_set or j in hub_set:
                    model.y[k].unfix()
                else:
                    model.y[k].fix(y_inc[k])

            hub_solver = Highs()
            hub_solver.config.time_limit = min(cfg.hub_fo_time_limit_sec, rem_budget)
            hub_solver.config.mip_gap = cfg.fo_subproblem_mip_gap
            hub_solver.config.warmstart = True
            hub_solver.config.load_solution = False
            hub_solver.highs_options["mip_find_analytic_centre"] = False
            hub_solver.highs_options["random_seed"] = 999 + pass_idx

            t_sub = time.perf_counter()
            res_hub = hub_solver.solve(model)
            sub_sec = time.perf_counter() - t_sub

            if res_hub.best_feasible_objective is not None:
                res_hub.solution_loader.load_vars()
                cand_obj = float(pyo.value(model.total_cost))
                if cand_obj < incumbent_obj - 1e-3:
                    incumbent_obj = cand_obj
                    z_inc, y_inc, e_inc = snapshot_integers()
                    pass_improved = True

                trace.fo_iterations.append(
                    {
                        "phase": f"hub_neighborhood_pass_{pass_idx + 1}",
                        "window_slots": "all_hubs",
                        "objective_usd": round(incumbent_obj, 2),
                        "subproblem_sec": round(sub_sec, 3),
                    }
                )

        if not pass_improved:
            break

    # Final clean LP evaluation with best integer incumbent (z, y) fixed so TU (e, g, M_v) are exact
    for h in inst.hub_nodes:
        model.z[h].fix(z_inc[h])
    for k in idx["loaded_index"]:
        model.y[k].fix(y_inc[k])
    for k in idx["empty_index"]:
        model.e[k].unfix()

    final_solver = Highs()
    final_solver.solve(model)

    total_sec = time.perf_counter() - t_start
    trace.total_time_sec = round(total_sec, 3)

    sol = extract_solution(
        inst=inst,
        model=model,
        solver_name="DSS_RollingHorizon_FO",
        status="matheuristic_converged",
        lower_bound=lower_bound_ref,
        solve_time_sec=total_sec,
    )
    return sol, trace
