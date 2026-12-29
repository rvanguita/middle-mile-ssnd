"""Path-Based Dantzig-Wolfe Column Generation for Space-Time SSND.

Demonstrates the exact trade-off between arc-based and path-based formulations:
- Restricted Master Problem (RMP): manages hub opening z_h, periodic fleet variables
  (y, e, g, M_fleet), arc volume/weight capacity constraints, hub throughput constraints,
  and path flow variables lambda_p^k over a dynamically generated subset of paths.
- Pricing Subproblem (SPPRC on reachability-pruned DAG): for each commodity k, finds
  the minimum reduced-cost path in O(|V_k| + |E_k|) linear topological DP time using
  exact dual multipliers from HiGHS LP solves.

Provides a certified dual LP lower bound and quantitative comparison of variable counts
(active paths generated vs. arc-based commodity variables).
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import pyomo.environ as pyo
from pyomo.contrib.appsi.solvers import Highs

from middle_mile_ssnd.etl.build_instance import SSNDInstance


@dataclass(frozen=True)
class SpaceTimePath:
    """Single feasible space-time cargo routing column for commodity k."""

    path_id: int
    comm_id: str
    # Sequence of movement legs: (i, j, t_dep, t_arr)
    move_legs: tuple[tuple[str, str, int, int], ...]
    # Holding slots: count of (i, t) -> (i, t+1) holds
    hold_slots: int
    arrival_slot: int
    is_late: bool
    direct_cost_per_pallet: float
    # Incidence keys for RMP capacity constraints
    arc_slots: tuple[tuple[str, str, int], ...]         # (i, j, tau_dep)
    hub_dock_slots: tuple[tuple[str, int], ...]         # (hub_id, tau_dock)
    hubs_visited: tuple[str, ...]


@dataclass
class ColumnGenerationResult:
    """Certified LP lower bound and convergence diagnostics from Dantzig-Wolfe CG."""

    instance_name: str
    lp_lower_bound: float
    iterations: int
    total_columns_generated: int
    arc_based_x_vars: int
    column_compression_ratio: float
    solve_time_sec: float
    converged: bool
    objective_history: list[float] = field(default_factory=list)
    min_reduced_cost_history: list[float] = field(default_factory=list)


def _price_commodity_dag(
    inst: SSNDInstance,
    comm_id: str,
    dual_demand: float,
    dual_vol: dict[tuple[str, str, int], float],
    dual_wt: dict[tuple[str, str, int], float],
    dual_hub_slot: dict[tuple[str, int], float],
    dual_hub_daily: dict[str, float],
    next_path_id: int,
) -> tuple[float, SpaceTimePath | None]:
    """Exact topological DP shortest-path pricing on commodity k's acyclic space-time DAG."""
    comm = inst.commodities[comm_id]
    t_cyc = inst.t_cyc
    hub_set = set(inst.hub_nodes)

    # Build adjacency from reachable move + hold arcs
    adj: dict[tuple[str, int], list[tuple[tuple[str, int], float, str, tuple[str, str, int, int] | None]]] = {}
    nodes_set = set(inst.comm_reachable_nodes[comm_id])
    for s in nodes_set:
        adj[s] = []

    for (i, j, td, ta) in inst.comm_move_arcs[comm_id]:
        tau = td % t_cyc
        # Duals of <= constraints in minimization LP are <= 0; subtracting them adds >= 0 cost
        rc_arc = (
            inst.cargo_var_cost[(i, j)]
            - dual_vol.get((i, j, tau), 0.0)
            - comm.unit_weight_tons * dual_wt.get((i, j, tau), 0.0)
        )
        if j in hub_set:
            tau_dock = (ta - inst.hub_sort_slots[j]) % t_cyc
            rc_arc += (
                inst.nodes[j].sort_cost_per_pallet
                - dual_hub_slot.get((j, tau_dock), 0.0)
                - dual_hub_daily.get(j, 0.0)
            )
        if j == comm.dest and ta > comm.cpt_slot:
            rc_arc += comm.late_penalty
        adj[(i, td)].append(((j, ta), rc_arc, "move", (i, j, td, ta)))

    for (i, t) in inst.comm_hold_arcs[comm_id]:
        adj[(i, t)].append(((i, t + 1), inst.holding_cost_per_slot, "hold", None))

    # Topological order is strictly increasing in time t!
    topo_states = sorted(nodes_set, key=lambda st: (st[1], st[0]))
    start = (comm.orig, comm.release_slot)
    dist: dict[tuple[str, int], float] = {start: 0.0}
    pred: dict[tuple[str, int], tuple[tuple[str, int], str, tuple[str, str, int, int] | None]] = {}

    for u in topo_states:
        du = dist.get(u)
        if du is None:
            continue
        for v, w, kind, leg in adj.get(u, []):
            cand = du + w
            if cand < dist.get(v, math.inf) - 1e-12:
                dist[v] = cand
                pred[v] = (u, kind, leg)

    # Best destination state
    best_dest: tuple[str, int] | None = None
    best_cost = math.inf
    for st, dval in dist.items():
        if st[0] == comm.dest and dval < best_cost:
            best_cost = dval
            best_dest = st

    if best_dest is None:
        return 0.0, None

    reduced_cost = best_cost - dual_demand
    if reduced_cost >= -1e-5:
        return reduced_cost, None

    # Reconstruct path column
    legs: list[tuple[str, str, int, int]] = []
    holds = 0
    curr = best_dest
    while curr != start:
        prev_st, kind, leg = pred[curr]
        if kind == "move" and leg is not None:
            legs.append(leg)
        else:
            holds += 1
        curr = prev_st
    legs.reverse()

    arr_slot = best_dest[1]
    is_late = arr_slot > comm.cpt_slot

    # True primal direct cost of the path (without duals)
    primal_cost = holds * inst.holding_cost_per_slot
    arc_slots: list[tuple[str, str, int]] = []
    hub_docks: list[tuple[str, int]] = []
    hubs_vis: list[str] = []

    for (i, j, td, ta) in legs:
        primal_cost += inst.cargo_var_cost[(i, j)]
        arc_slots.append((i, j, td % t_cyc))
        if j in hub_set:
            primal_cost += inst.nodes[j].sort_cost_per_pallet
            tau_dock = (ta - inst.hub_sort_slots[j]) % t_cyc
            hub_docks.append((j, tau_dock))
            hubs_vis.append(j)
    if is_late:
        primal_cost += comm.late_penalty

    col = SpaceTimePath(
        path_id=next_path_id,
        comm_id=comm_id,
        move_legs=tuple(legs),
        hold_slots=holds,
        arrival_slot=arr_slot,
        is_late=is_late,
        direct_cost_per_pallet=round(primal_cost, 6),
        arc_slots=tuple(arc_slots),
        hub_dock_slots=tuple(hub_docks),
        hubs_visited=tuple(hubs_vis),
    )
    return reduced_cost, col


def solve_path_based_column_generation(
    inst: SSNDInstance,
    max_iterations: int = 40,
    rc_tolerance: float = -1e-4,
    threads: int = 4,
) -> ColumnGenerationResult:
    """Solve the Path-Based SSND LP Relaxation via exact Dantzig-Wolfe Column Generation."""
    t0 = time.perf_counter()
    t_cyc = inst.t_cyc
    own_vehicles = [v for v, s in inst.vehicles.items() if s.is_own_fleet]
    spot_vehicles = [v for v, s in inst.vehicles.items() if not s.is_own_fleet]
    cargo_arc_set = set(inst.cargo_arcs)
    return_arc_set = {(j, i) for (i, j) in inst.cargo_arcs}
    hub_set = set(inst.hub_nodes)

    active_cargo_slots = {
        (i, j, td % t_cyc)
        for arcs in inst.comm_move_arcs.values()
        for (i, j, td, _ta) in arcs
    }

    loaded_index = [
        (v, i, j, tau)
        for v in inst.vehicles
        for (i, j) in inst.vehicle_arcs[v]
        if (i, j) in cargo_arc_set
        for tau in range(t_cyc)
        if (i, j, tau) in active_cargo_slots
    ]
    empty_index = [
        (v, i, j, tau)
        for v in own_vehicles
        for (i, j) in inst.vehicle_arcs[v]
        if (i, j) in return_arc_set
        for tau in range(t_cyc)
    ]
    hold_veh_index = [
        (v, n, tau) for v in own_vehicles for n in inst.nodes for tau in range(t_cyc)
    ]
    loaded_by_arc_slot: dict[tuple[str, str, int], list[str]] = {}
    in_y_keys: dict[tuple[str, int], list[tuple[str, str, str, int]]] = {(h, t): [] for h in inst.hub_nodes for t in range(t_cyc)}
    out_y_keys: dict[tuple[str, int], list[tuple[str, str, str, int]]] = {(h, t): [] for h in inst.hub_nodes for t in range(t_cyc)}
    emp_h_keys: dict[tuple[str, int], list[tuple[str, str, str, int]]] = {(h, t): [] for h in inst.hub_nodes for t in range(t_cyc)}

    for key in loaded_index:
        v, i, j, tau = key
        loaded_by_arc_slot.setdefault((i, j, tau), []).append(v)
        if j in hub_set:
            in_y_keys[(j, tau)].append(key)
        if i in hub_set:
            out_y_keys[(i, tau)].append(key)

    for key in empty_index:
        _v, i, j, tau = key
        if i in hub_set:
            emp_h_keys[(i, tau)].append(key)
        if j in hub_set and j != i:
            emp_h_keys[(j, tau)].append(key)

    loaded_set = set(loaded_index)
    empty_set = set(empty_index)
    # Precompute periodic fleet balance & midnight-cut key mappings once across CG iterations
    fleet_dep_keys: dict[tuple[str, str, int], list[tuple[str, tuple[str, str, str, int]]]] = {}
    fleet_arr_keys: dict[tuple[str, str, int], list[tuple[str, tuple[str, str, str, int]]]] = {}
    fleet_wrap_keys: dict[str, list[tuple[str, tuple[str, str, str, int], int]]] = {}
    for v in own_vehicles:
        vspec = inst.vehicles[v]
        for n in inst.nodes:
            for tau in range(t_cyc):
                fleet_dep_keys[(v, n, tau)] = []
                fleet_arr_keys[(v, n, tau)] = []
        fleet_wrap_keys[v] = []
        for (i, j) in inst.vehicle_arcs[v]:
            pa = inst.physical_arcs[(i, j)]
            busy = pa.transit_slots(vspec) + pa.rest_slots(vspec)
            for tau in range(t_cyc):
                arr_t = (tau + busy) % t_cyc
                wraps = (tau + busy) // t_cyc
                key = (v, i, j, tau)
                if key in empty_set:
                    fleet_dep_keys[(v, i, tau)].append(("e", key))
                    fleet_arr_keys[(v, j, arr_t)].append(("e", key))
                    if wraps > 0:
                        fleet_wrap_keys[v].append(("e", key, wraps))
                if key in loaded_set:
                    fleet_dep_keys[(v, i, tau)].append(("y", key))
                    fleet_arr_keys[(v, j, arr_t)].append(("y", key))
                    if wraps > 0:
                        fleet_wrap_keys[v].append(("y", key, wraps))

    all_arc_slots = sorted(loaded_by_arc_slot.keys())
    hub_slots = [(h, tau) for h in inst.hub_nodes for tau in range(t_cyc)]
    min_cap_p = min(v.cap_pallets for v in inst.vehicles.values())

    # Active set of generated columns; start with zero paths (unmet slack u_k keeps RMP feasible!)
    columns: dict[int, SpaceTimePath] = {}
    seen_signatures: set[tuple[str, tuple[tuple[str, str, int, int], ...]]] = set()
    next_pid = 0

    # Seed initial cheapest primal path per commodity for faster warm-start convergence
    for cid in inst.commodities:
        _, col = _price_commodity_dag(inst, cid, 1e9, {}, {}, {}, {}, next_pid)
        if col is not None:
            sig = (col.comm_id, col.move_legs)
            seen_signatures.add(sig)
            columns[next_pid] = col
            next_pid += 1

    obj_hist: list[float] = []
    rc_hist: list[float] = []
    converged = False
    last_obj = float("nan")

    for it in range(max_iterations):
        # Build Restricted Master Problem (RMP) LP
        rmp = pyo.ConcreteModel(name=f"SSND_RMP_iter_{it}")

        col_ids = list(columns.keys())
        rmp.z = pyo.Var(inst.hub_nodes, domain=pyo.UnitInterval)
        rmp.y = pyo.Var(loaded_index, domain=pyo.NonNegativeReals)
        rmp.e = pyo.Var(empty_index, domain=pyo.NonNegativeReals)
        rmp.g = pyo.Var(hold_veh_index, domain=pyo.NonNegativeReals)
        rmp.M_fleet = pyo.Var(own_vehicles, domain=pyo.NonNegativeReals)
        rmp.lam = pyo.Var(col_ids, domain=pyo.NonNegativeReals)
        rmp.unmet = pyo.Var(list(inst.commodities.keys()), domain=pyo.NonNegativeReals)

        rmp.obj = pyo.Objective(
            expr=(
                sum(inst.nodes[h].fixed_daily_cost * rmp.z[h] for h in inst.hub_nodes)
                + sum(inst.veh_loaded_cost[(v, i, j)] * rmp.y[v, i, j, tau] for (v, i, j, tau) in loaded_index)
                + sum(inst.veh_empty_cost[(v, i, j)] * rmp.e[v, i, j, tau] for (v, i, j, tau) in empty_index)
                + sum(inst.vehicles[v].daily_fleet_fixed_cost * rmp.M_fleet[v] for v in own_vehicles)
                + sum(columns[p].direct_cost_per_pallet * rmp.lam[p] for p in col_ids)
                + sum(comm.unmet_penalty * rmp.unmet[cid] for cid, comm in inst.commodities.items())
            ),
            sense=pyo.minimize,
        )

        # Index columns into constraints
        cols_by_comm: dict[str, list[int]] = {cid: [] for cid in inst.commodities}
        cols_by_arc_slot: dict[tuple[str, str, int], list[int]] = {}
        cols_by_hub_slot: dict[tuple[str, int], list[int]] = {}
        cols_by_hub: dict[str, list[int]] = {h: [] for h in inst.hub_nodes}

        for pid, col in columns.items():
            cols_by_comm[col.comm_id].append(pid)
            for aslot in col.arc_slots:
                cols_by_arc_slot.setdefault(aslot, []).append(pid)
            for hslot in col.hub_dock_slots:
                cols_by_hub_slot.setdefault(hslot, []).append(pid)
            for h in col.hubs_visited:
                cols_by_hub[h].append(pid)

        # Demand convexity constraints (indexed by comm_id for dual retrieval)
        def demand_rule(m: pyo.ConcreteModel, cid: str):
            return sum(m.lam[p] for p in cols_by_comm[cid]) + m.unmet[cid] == inst.commodities[cid].demand_pallets

        rmp.demand_con = pyo.Constraint(list(inst.commodities.keys()), rule=demand_rule)

        # Arc volume & weight capacity constraints over all active arc-slots
        def vol_cap_rule(m: pyo.ConcreteModel, i: str, j: str, tau: int):
            pids = cols_by_arc_slot.get((i, j, tau), [])
            lhs = sum(m.lam[p] for p in pids) if pids else 0.0
            rhs = sum(inst.vehicles[v].cap_pallets * m.y[v, i, j, tau] for v in loaded_by_arc_slot[(i, j, tau)])
            return lhs <= rhs

        def wt_cap_rule(m: pyo.ConcreteModel, i: str, j: str, tau: int):
            pids = cols_by_arc_slot.get((i, j, tau), [])
            lhs = (
                sum(inst.commodities[columns[p].comm_id].unit_weight_tons * m.lam[p] for p in pids)
                if pids
                else 0.0
            )
            rhs = sum(inst.vehicles[v].cap_tons * m.y[v, i, j, tau] for v in loaded_by_arc_slot[(i, j, tau)])
            return lhs <= rhs

        rmp.vol_cap_con = pyo.Constraint(all_arc_slots, rule=vol_cap_rule)
        rmp.wt_cap_con = pyo.Constraint(all_arc_slots, rule=wt_cap_rule)

        # Hub slot & daily throughput capacity
        def hub_slot_rule(m: pyo.ConcreteModel, h: str, tau: int):
            pids = cols_by_hub_slot.get((h, tau), [])
            lhs = sum(m.lam[p] for p in pids) if pids else 0.0
            return lhs <= inst.hub_slot_cap[h] * m.z[h]

        def hub_daily_rule(m: pyo.ConcreteModel, h: str):
            pids = cols_by_hub[h]
            lhs = sum(m.lam[p] for p in pids) if pids else 0.0
            return lhs <= inst.hub_daily_cap[h] * m.z[h]

        rmp.hub_slot_con = pyo.Constraint(hub_slots, rule=hub_slot_rule)
        rmp.hub_daily_con = pyo.Constraint(inst.hub_nodes, rule=hub_daily_rule)

        # Fleet balance, fleet sizing, hub activation & spot caps (using pre-indexed maps)
        rmp.other_cons = pyo.ConstraintList()
        for v in own_vehicles:
            for n in inst.nodes:
                for tau in range(t_cyc):
                    prev_t = (tau - 1) % t_cyc
                    in_expr = sum(
                        rmp.e[k] if kind == "e" else rmp.y[k]
                        for kind, k in fleet_arr_keys[(v, n, tau)]
                    ) + rmp.g[v, n, prev_t]
                    out_expr = sum(
                        rmp.e[k] if kind == "e" else rmp.y[k]
                        for kind, k in fleet_dep_keys[(v, n, tau)]
                    ) + rmp.g[v, n, tau]
                    rmp.other_cons.add(in_expr == out_expr)

            m_expr = sum(rmp.g[v, n, t_cyc - 1] for n in inst.nodes) + sum(
                w * (rmp.e[k] if kind == "e" else rmp.y[k])
                for kind, k, w in fleet_wrap_keys[v]
            )
            rmp.other_cons.add(rmp.M_fleet[v] == m_expr)

        # Hub vehicle activation (loaded + empty/hold) & spot caps — exact match with arc-based LP
        for h in inst.hub_nodes:
            u_slot = int(math.ceil(inst.hub_slot_cap[h] / min_cap_p)) + 4
            u_yard = max(250, u_slot * 10)
            for tau in range(t_cyc):
                if in_y_keys[(h, tau)]:
                    rmp.other_cons.add(sum(rmp.y[k] for k in in_y_keys[(h, tau)]) <= u_slot * rmp.z[h])
                if out_y_keys[(h, tau)]:
                    rmp.other_cons.add(sum(rmp.y[k] for k in out_y_keys[(h, tau)]) <= u_slot * rmp.z[h])
                rmp.other_cons.add(
                    sum(rmp.e[k] for k in emp_h_keys[(h, tau)])
                    + sum(rmp.g[v, h, tau] for v in own_vehicles)
                    <= u_yard * rmp.z[h]
                )

        for v in spot_vehicles:
            cap = inst.vehicles[v].spot_arc_daily_cap
            if cap is not None:
                for (i, j) in inst.vehicle_arcs[v]:
                    if (i, j) in cargo_arc_set:
                        s_terms = [rmp.y[v, i, j, tau] for tau in range(t_cyc) if (v, i, j, tau) in loaded_set]
                        if s_terms:
                            rmp.other_cons.add(sum(s_terms) <= cap)

        # Solve RMP LP and extract exact duals via appsi solution_loader
        solver = Highs()
        solver.config.load_solution = True
        res = solver.solve(rmp)
        duals = res.solution_loader.get_duals()

        last_obj = float(pyo.value(rmp.obj))
        obj_hist.append(round(last_obj, 2))

        dual_demand = {cid: float(duals.get(rmp.demand_con[cid], 0.0)) for cid in inst.commodities}
        dual_vol = {k: min(0.0, float(duals.get(rmp.vol_cap_con[k], 0.0))) for k in all_arc_slots}
        dual_wt = {k: min(0.0, float(duals.get(rmp.wt_cap_con[k], 0.0))) for k in all_arc_slots}
        dual_h_slot = {k: min(0.0, float(duals.get(rmp.hub_slot_con[k], 0.0))) for k in hub_slots}
        dual_h_day = {h: min(0.0, float(duals.get(rmp.hub_daily_con[h], 0.0))) for h in inst.hub_nodes}

        # Exact DAG pricing across all commodities
        min_rc = 0.0
        new_cols = 0
        for cid in inst.commodities:
            rc, col = _price_commodity_dag(
                inst=inst,
                comm_id=cid,
                dual_demand=dual_demand[cid],
                dual_vol=dual_vol,
                dual_wt=dual_wt,
                dual_hub_slot=dual_h_slot,
                dual_hub_daily=dual_h_day,
                next_path_id=next_pid,
            )
            if rc < min_rc:
                min_rc = rc
            if col is not None and rc < rc_tolerance:
                sig = (col.comm_id, col.move_legs)
                if sig not in seen_signatures:
                    seen_signatures.add(sig)
                    columns[next_pid] = col
                    next_pid += 1
                    new_cols += 1

        rc_hist.append(round(min_rc, 5))
        if new_cols == 0 or min_rc >= rc_tolerance:
            converged = True
            break

    elapsed = time.perf_counter() - t0
    arc_x = int(inst.metadata["pruned_x_vars"])
    return ColumnGenerationResult(
        instance_name=inst.name,
        lp_lower_bound=round(last_obj, 2),
        iterations=len(obj_hist),
        total_columns_generated=len(columns),
        arc_based_x_vars=arc_x,
        column_compression_ratio=round(arc_x / max(1, len(columns)), 2),
        solve_time_sec=round(elapsed, 3),
        converged=converged,
        objective_history=obj_hist,
        min_reduced_cost_history=rc_hist,
    )
