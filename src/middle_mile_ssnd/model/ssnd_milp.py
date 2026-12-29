"""Exact Integrated Space-Time Scheduled Service Network Design (SSND) MILP in Pyomo.

Mathematical formulation:
- Periodic 24-hour fleet & service cycle (tau in T_cyc, modulo arithmetic) for zero
  end-of-horizon distortion, exact steady-state fleet sizing M_v, and 100% empty miles.
- Unrolled 48-hour acyclic cargo DAG (t in T_ext) for cycle-free multi-day freight flow,
  exact hub sortation dwell delta_h, and exact CPT / late / unmet SLA accounting.
- Dual-dimension capacity coupling (volume in pallets AND weight in metric tons).
- Strong disaggregated forcing inequalities (Gendron & Crainic 1994) without weak Big-M.
- Full FMCSA HOS compliance (11h drive, 14h duty, 30m break >8h, 10h mandatory rest).
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any

import pyomo.environ as pyo
from pyomo.contrib.appsi.solvers import Highs

from middle_mile_ssnd.etl.build_instance import SSNDInstance


@dataclass
class SolverOptions:
    """Configuration options for solving the SSND MILP."""

    time_limit_sec: float = 180.0
    mip_rel_gap: float = 0.005  # 0.5% optimality gap target
    use_strong_forcing: bool = True
    relax_integrality: bool = False
    disabled_hubs: tuple[str, ...] = ()
    fixed_open_hubs: tuple[str, ...] = ()
    threads: int = 4
    verbose: bool = False


@dataclass
class SSNDSolution:
    """Extracted, strongly typed solution returned by exact or heuristic solvers."""

    instance_name: str
    solver_name: str
    status: str
    objective_value: float
    lower_bound: float
    mip_gap_pct: float
    solve_time_sec: float
    open_hubs: list[str]
    fleet_size: dict[str, float]  # v -> M_v
    loaded_trucks: dict[tuple[str, str, str, int], float]   # (v, i, j, tau) -> count
    empty_trucks: dict[tuple[str, str, str, int], float]    # (v, i, j, tau) -> count
    holding_trucks: dict[tuple[str, str, int], float]       # (v, i, tau) -> count
    cargo_flows: dict[tuple[str, str, str, int, int], float]  # (k, i, j, t_dep, t_arr) -> pallets
    cargo_holds: dict[tuple[str, str, int], float]          # (k, i, t) -> pallets
    late_pallets: dict[str, float]
    unmet_pallets: dict[str, float]
    cost_breakdown: dict[str, float] = field(default_factory=dict)
    model_stats: dict[str, Any] = field(default_factory=dict)


def build_ssnd_pyomo_model(
    inst: SSNDInstance,
    options: SolverOptions | None = None,
) -> pyo.ConcreteModel:
    """Construct the exact algebraic Pyomo MILP matching Section 3 LaTeX equations."""
    opts = options or SolverOptions()
    m = pyo.ConcreteModel(name=f"SSND_{inst.name}")

    t_cyc = inst.t_cyc
    own_vehicles = [v for v, spec in inst.vehicles.items() if spec.is_own_fleet]
    spot_vehicles = [v for v, spec in inst.vehicles.items() if not spec.is_own_fleet]
    cargo_arc_set = set(inst.cargo_arcs)
    return_arc_set = {(j, i) for (i, j) in inst.cargo_arcs}

    # Commodity flow index sets (exact reachability-pruned) FIRST so we can also
    # prune dominated zero-demand loaded vehicle slots (i, j, tau) with zero loss of optimality!
    x_index: list[tuple[str, str, str, int, int]] = []
    h_index: list[tuple[str, str, int]] = []
    # Fast lookup maps for constraint construction
    x_by_arc_slot: dict[tuple[str, str, int], list[tuple[str, str, str, int, int]]] = {}
    x_hub_in_slot: dict[tuple[str, int], list[tuple[str, str, str, int, int]]] = {}
    x_hub_in_all: dict[str, list[tuple[str, str, str, int, int]]] = {h: [] for h in inst.hub_nodes}
    x_out_state: dict[tuple[str, str, int], list[tuple[str, str, str, int, int]]] = {}
    x_in_state: dict[tuple[str, str, int], list[tuple[str, str, str, int, int]]] = {}
    x_dest_ontime: dict[str, list[tuple[str, str, str, int, int]]] = {k: [] for k in inst.commodities}
    x_dest_late: dict[str, list[tuple[str, str, str, int, int]]] = {k: [] for k in inst.commodities}
    h_set_by_comm: dict[str, set[tuple[str, int]]] = {}

    hub_set = set(inst.hub_nodes)

    for cid, comm in inst.commodities.items():
        h_set_by_comm[cid] = set(inst.comm_hold_arcs[cid])
        for (i, t) in inst.comm_hold_arcs[cid]:
            h_index.append((cid, i, t))

        for (i, j, t_dep, t_arr) in inst.comm_move_arcs[cid]:
            key = (cid, i, j, t_dep, t_arr)
            x_index.append(key)
            tau_dep = t_dep % t_cyc
            x_by_arc_slot.setdefault((i, j, tau_dep), []).append(key)
            x_out_state.setdefault((cid, i, t_dep), []).append(key)
            x_in_state.setdefault((cid, j, t_arr), []).append(key)

            if j in hub_set:
                # Arrival at hub dock before sortation dwell occurs at t_arr - sort_slots[j]
                t_dock = t_arr - inst.hub_sort_slots[j]
                tau_dock = t_dock % t_cyc
                x_hub_in_slot.setdefault((j, tau_dock), []).append(key)
                x_hub_in_all[j].append(key)

            if j == comm.dest:
                if t_arr <= comm.cpt_slot:
                    x_dest_ontime[cid].append(key)
                else:
                    x_dest_late[cid].append(key)

    # Exact dominated-slot pruning for loaded vehicles y: only create y on (i, j, tau)
    # where at least one commodity can legally depart; empty e lives on return-rebalance arcs.
    loaded_index: list[tuple[str, str, str, int]] = []
    empty_index: list[tuple[str, str, str, int]] = []
    hold_veh_index: list[tuple[str, str, int]] = []

    for vid, vspec in inst.vehicles.items():
        for (i, j) in inst.vehicle_arcs[vid]:
            for tau in range(t_cyc):
                if (i, j) in cargo_arc_set and (i, j, tau) in x_by_arc_slot:
                    loaded_index.append((vid, i, j, tau))
                if vspec.is_own_fleet and (i, j) in return_arc_set:
                    empty_index.append((vid, i, j, tau))
        if vspec.is_own_fleet:
            for n in inst.nodes:
                for tau in range(t_cyc):
                    hold_veh_index.append((vid, n, tau))

    # Vehicle domain (integer or relaxed continuous for LP ablation)
    # Theorem (Hoffman-Kruskal Total Unimodularity): Given integer (z, y), the residual
    # empty-repositioning & holding subproblem in (e, g) for each own fleet v is a pure
    # uncapacitated minimum-cost circulation with integer net supplies b_{i,tau}(y).
    # Hence every basic optimal Simplex solution for (e, g) is automatically integer!
    z_domain = pyo.UnitInterval if opts.relax_integrality else pyo.Binary
    veh_domain = pyo.NonNegativeReals if opts.relax_integrality else pyo.NonNegativeIntegers

    # -----------------------------------------------------------------------
    # Decision Variables
    # -----------------------------------------------------------------------
    m.z = pyo.Var(inst.hub_nodes, domain=z_domain)
    m.y = pyo.Var(loaded_index, domain=veh_domain)
    m.e = pyo.Var(empty_index, domain=pyo.NonNegativeReals)
    m.g = pyo.Var(hold_veh_index, domain=pyo.NonNegativeReals)
    m.M_fleet = pyo.Var(own_vehicles, domain=pyo.NonNegativeReals)

    m.x = pyo.Var(x_index, domain=pyo.NonNegativeReals)
    m.h_flow = pyo.Var(h_index, domain=pyo.NonNegativeReals)
    m.late = pyo.Var(list(inst.commodities.keys()), domain=pyo.NonNegativeReals)
    m.unmet = pyo.Var(list(inst.commodities.keys()), domain=pyo.NonNegativeReals)

    # Apply disabled / forced-open hub decisions (for disruption sensitivity & Benders/matheuristic)
    for h in opts.disabled_hubs:
        if h in m.z:
            m.z[h].fix(0.0)
    for h in opts.fixed_open_hubs:
        if h in m.z:
            m.z[h].fix(1.0)

    # -----------------------------------------------------------------------
    # Objective Function (Minimize Total Daily Cost)
    # -----------------------------------------------------------------------
    hub_fixed_expr = sum(inst.nodes[h].fixed_daily_cost * m.z[h] for h in inst.hub_nodes)

    veh_loaded_expr = sum(
        inst.veh_loaded_cost[(v, i, j)] * m.y[v, i, j, tau]
        for (v, i, j, tau) in loaded_index
    )

    veh_empty_expr = sum(
        inst.veh_empty_cost[(v, i, j)] * m.e[v, i, j, tau]
        for (v, i, j, tau) in empty_index
    )

    fleet_fixed_expr = sum(
        inst.vehicles[v].daily_fleet_fixed_cost * m.M_fleet[v] for v in own_vehicles
    )

    cargo_var_expr = sum(
        inst.cargo_var_cost[(i, j)] * m.x[cid, i, j, t_dep, t_arr]
        for (cid, i, j, t_dep, t_arr) in x_index
    )

    cargo_hold_expr = sum(
        inst.holding_cost_per_slot * m.h_flow[cid, i, t]
        for (cid, i, t) in h_index
    )

    hub_sort_expr = sum(
        inst.nodes[h].sort_cost_per_pallet * m.x[key]
        for h in inst.hub_nodes
        for key in x_hub_in_all[h]
    )

    sla_penalty_expr = sum(
        comm.late_penalty * m.late[cid] + comm.unmet_penalty * m.unmet[cid]
        for cid, comm in inst.commodities.items()
    )

    m.total_cost = pyo.Objective(
        expr=(
            hub_fixed_expr
            + veh_loaded_expr
            + veh_empty_expr
            + fleet_fixed_expr
            + cargo_var_expr
            + cargo_hold_expr
            + hub_sort_expr
            + sla_penalty_expr
        ),
        sense=pyo.minimize,
    )

    # -----------------------------------------------------------------------
    # Constraint 1: Commodity Space-Time Flow Conservation & CPT/SLA Accounting
    # -----------------------------------------------------------------------
    m.comm_origin_con = pyo.ConstraintList()
    m.comm_inter_con = pyo.ConstraintList()
    m.comm_late_con = pyo.ConstraintList()
    m.comm_dest_con = pyo.ConstraintList()

    for cid, comm in inst.commodities.items():
        orig_state = (comm.orig, comm.release_slot)
        out_orig = sum(m.x[k] for k in x_out_state.get((cid, comm.orig, comm.release_slot), []))
        hold_orig = (
            m.h_flow[cid, comm.orig, comm.release_slot]
            if orig_state in h_set_by_comm[cid]
            else 0.0
        )
        m.comm_origin_con.add(out_orig + hold_orig + m.unmet[cid] == comm.demand_pallets)

        # Intermediate space-time states (neither origin release nor destination)
        for (node_i, t) in sorted(inst.comm_reachable_nodes[cid]):
            if (node_i, t) == orig_state or node_i == comm.dest:
                continue
            inflow = sum(m.x[k] for k in x_in_state.get((cid, node_i, t), []))
            hold_in = m.h_flow[cid, node_i, t - 1] if (node_i, t - 1) in h_set_by_comm[cid] else 0.0
            outflow = sum(m.x[k] for k in x_out_state.get((cid, node_i, t), []))
            hold_out = m.h_flow[cid, node_i, t] if (node_i, t) in h_set_by_comm[cid] else 0.0
            m.comm_inter_con.add(inflow + hold_in == outflow + hold_out)

        # Late arrivals & destination mass balance
        late_inflow = sum(m.x[k] for k in x_dest_late[cid])
        ontime_inflow = sum(m.x[k] for k in x_dest_ontime[cid])
        m.comm_late_con.add(m.late[cid] == late_inflow)
        m.comm_dest_con.add(ontime_inflow + m.late[cid] + m.unmet[cid] == comm.demand_pallets)

    # -----------------------------------------------------------------------
    # Constraint 2: Dual Vehicle Capacity Coupling (Volume & Weight)
    #               + Strong Disaggregated Forcing Inequalities
    # -----------------------------------------------------------------------
    m.cap_vol_con = pyo.ConstraintList()
    m.cap_wt_con = pyo.ConstraintList()
    m.strong_forcing_con = pyo.ConstraintList()

    loaded_by_arc_slot: dict[tuple[str, str, int], list[str]] = {}
    for (v, i, j, tau) in loaded_index:
        loaded_by_arc_slot.setdefault((i, j, tau), []).append(v)

    for (i, j, tau), x_keys in x_by_arc_slot.items():
        elig_v = loaded_by_arc_slot.get((i, j, tau), [])
        vol_cap = sum(inst.vehicles[v].cap_pallets * m.y[v, i, j, tau] for v in elig_v)
        wt_cap = sum(inst.vehicles[v].cap_tons * m.y[v, i, j, tau] for v in elig_v)

        m.cap_vol_con.add(sum(m.x[k] for k in x_keys) <= vol_cap)
        m.cap_wt_con.add(
            sum(inst.commodities[k[0]].unit_weight_tons * m.x[k] for k in x_keys) <= wt_cap
        )

        if opts.use_strong_forcing:
            # Disaggregated Strong Forcing: x^k_{ijt} <= sum_v min(d_k, Q_v^vol, Q_v^wt / w_k) y^v_{ij,tau}
            # Filter out mathematically redundant rows where d_k >= max_v Q_v (dominated by aggregate cap!)
            by_comm: dict[str, list[tuple[str, str, str, int, int]]] = {}
            for k in x_keys:
                by_comm.setdefault(k[0], []).append(k)
            for cid, c_keys in by_comm.items():
                comm = inst.commodities[cid]
                tightens = any(
                    comm.demand_pallets < min(inst.vehicles[v].cap_pallets, inst.vehicles[v].cap_tons / comm.unit_weight_tons) - 1e-6
                    for v in elig_v
                )
                if not tightens:
                    continue
                rhs = sum(
                    min(
                        comm.demand_pallets,
                        inst.vehicles[v].cap_pallets,
                        inst.vehicles[v].cap_tons / comm.unit_weight_tons,
                    )
                    * m.y[v, i, j, tau]
                    for v in elig_v
                )
                m.strong_forcing_con.add(sum(m.x[k] for k in c_keys) <= rhs)

    # -----------------------------------------------------------------------
    # Constraint 3: Periodic Fleet Flow Conservation (Loaded + Empty + Hold)
    #               with Mandatory FMCSA HOS Post-Trip Rest rho_{ij}^v
    #               and Exact Steady-State Fleet Size M_v (Midnight Cut)
    # -----------------------------------------------------------------------
    m.fleet_balance_con = pyo.ConstraintList()
    m.fleet_size_con = pyo.ConstraintList()

    loaded_set = set(loaded_index)
    empty_set = set(empty_index)

    for v in own_vehicles:
        vspec = inst.vehicles[v]
        # Pre-index departures and arrivals at each (node, tau)
        dep_map: dict[tuple[str, int], list[Any]] = {(n, tau): [] for n in inst.nodes for tau in range(t_cyc)}
        arr_map: dict[tuple[str, int], list[Any]] = {(n, tau): [] for n in inst.nodes for tau in range(t_cyc)}
        midnight_cross_terms: list[Any] = []

        for (i, j) in inst.vehicle_arcs[v]:
            pa = inst.physical_arcs[(i, j)]
            busy_slots = pa.transit_slots(vspec) + pa.rest_slots(vspec)
            for tau in range(t_cyc):
                arr_tau = (tau + busy_slots) % t_cyc
                wraps = (tau + busy_slots) // t_cyc

                # Empty arc exists on return-rebalancing corridors
                if (v, i, j, tau) in empty_set:
                    dep_map[(i, tau)].append(m.e[v, i, j, tau])
                    arr_map[(j, arr_tau)].append(m.e[v, i, j, tau])
                    if wraps > 0:
                        midnight_cross_terms.append(wraps * m.e[v, i, j, tau])

                # Loaded arc exists if (i, j, tau) is reachable by >=1 commodity
                if (v, i, j, tau) in loaded_set:
                    dep_map[(i, tau)].append(m.y[v, i, j, tau])
                    arr_map[(j, arr_tau)].append(m.y[v, i, j, tau])
                    if wraps > 0:
                        midnight_cross_terms.append(wraps * m.y[v, i, j, tau])

        for n in inst.nodes:
            midnight_cross_terms.append(m.g[v, n, t_cyc - 1])
            for tau in range(t_cyc):
                prev_tau = (tau - 1) % t_cyc
                inflow = sum(arr_map[(n, tau)]) + m.g[v, n, prev_tau]
                outflow = sum(dep_map[(n, tau)]) + m.g[v, n, tau]
                m.fleet_balance_con.add(inflow == outflow)

        m.fleet_size_con.add(m.M_fleet[v] == sum(midnight_cross_terms))

    # -----------------------------------------------------------------------
    # Constraint 4: Hub Sortation Throughput (Per-Slot & Daily) & Tight Hub Activation
    # -----------------------------------------------------------------------
    m.hub_slot_cap_con = pyo.ConstraintList()
    m.hub_daily_cap_con = pyo.ConstraintList()
    m.hub_veh_activation_con = pyo.ConstraintList()

    min_cap_pallets = min(v.cap_pallets for v in inst.vehicles.values())
    loaded_in_hub: dict[tuple[str, int], list[Any]] = {(h, tau): [] for h in inst.hub_nodes for tau in range(t_cyc)}
    loaded_out_hub: dict[tuple[str, int], list[Any]] = {(h, tau): [] for h in inst.hub_nodes for tau in range(t_cyc)}
    empty_hub_touch: dict[tuple[str, int], list[Any]] = {(h, tau): [] for h in inst.hub_nodes for tau in range(t_cyc)}

    for (v, i, j, tau) in loaded_index:
        if j in hub_set:
            loaded_in_hub[(j, tau)].append(m.y[v, i, j, tau])
        if i in hub_set:
            loaded_out_hub[(i, tau)].append(m.y[v, i, j, tau])

    for (v, i, j, tau) in empty_index:
        if j in hub_set:
            empty_hub_touch[(j, tau)].append(m.e[v, i, j, tau])
        if i in hub_set:
            empty_hub_touch[(i, tau)].append(m.e[v, i, j, tau])

    for h in inst.hub_nodes:
        # Daily throughput
        if x_hub_in_all[h]:
            m.hub_daily_cap_con.add(
                sum(m.x[k] for k in x_hub_in_all[h]) <= inst.hub_daily_cap[h] * m.z[h]
            )
        # Tight physical upper bound on loaded trucks per slot at hub h;
        # Non-binding yard upper bound for open hubs preserves exact TU of (e, g)
        u_slot = int(math.ceil(inst.hub_slot_cap[h] / min_cap_pallets)) + 4
        u_yard = max(250, u_slot * 10)

        for tau in range(t_cyc):
            slot_keys = x_hub_in_slot.get((h, tau), [])
            if slot_keys:
                m.hub_slot_cap_con.add(
                    sum(m.x[k] for k in slot_keys) <= inst.hub_slot_cap[h] * m.z[h]
                )
            if loaded_in_hub[(h, tau)]:
                m.hub_veh_activation_con.add(sum(loaded_in_hub[(h, tau)]) <= u_slot * m.z[h])
            if loaded_out_hub[(h, tau)]:
                m.hub_veh_activation_con.add(sum(loaded_out_hub[(h, tau)]) <= u_slot * m.z[h])
            hold_terms = [m.g[v, h, tau] for v in own_vehicles]
            m.hub_veh_activation_con.add(
                sum(empty_hub_touch[(h, tau)]) + sum(hold_terms) <= u_yard * m.z[h]
            )

    # -----------------------------------------------------------------------
    # Constraint 5: Spot Carrier Corridor Availability Cap
    # -----------------------------------------------------------------------
    m.spot_cap_con = pyo.ConstraintList()
    for v in spot_vehicles:
        cap = inst.vehicles[v].spot_arc_daily_cap
        if cap is None:
            continue
        for (i, j) in inst.vehicle_arcs[v]:
            if (i, j) in cargo_arc_set:
                spot_terms = [m.y[v, i, j, tau] for tau in range(t_cyc) if (v, i, j, tau) in loaded_set]
                if spot_terms:
                    m.spot_cap_con.add(sum(spot_terms) <= cap)

    # Store metadata for fast post-processing
    m._ssnd_indices = {
        "loaded_index": loaded_index,
        "empty_index": empty_index,
        "hold_veh_index": hold_veh_index,
        "x_index": x_index,
        "h_index": h_index,
        "x_hub_in_all": x_hub_in_all,
        "own_vehicles": own_vehicles,
    }
    return m


def extract_solution(
    inst: SSNDInstance,
    model: pyo.ConcreteModel,
    solver_name: str,
    status: str,
    lower_bound: float,
    solve_time_sec: float,
) -> SSNDSolution:
    """Extract numeric decision values and exact cost breakdown from a solved Pyomo model."""
    idx = model._ssnd_indices
    eps = 1e-6

    obj_val = float(pyo.value(model.total_cost))
    gap_pct = (
        max(0.0, (obj_val - lower_bound) / max(1e-9, abs(obj_val)) * 100.0)
        if math.isfinite(lower_bound) and obj_val > 0
        else 0.0
    )

    open_hubs = [h for h in inst.hub_nodes if float(pyo.value(model.z[h])) > 0.5]
    fleet_size = {v: round(float(pyo.value(model.M_fleet[v])), 4) for v in idx["own_vehicles"]}

    loaded_trucks: dict[tuple[str, str, str, int], float] = {}
    for key in idx["loaded_index"]:
        val = float(pyo.value(model.y[key]))
        if val > eps:
            loaded_trucks[key] = val

    empty_trucks: dict[tuple[str, str, str, int], float] = {}
    for key in idx["empty_index"]:
        val = float(pyo.value(model.e[key]))
        if val > eps:
            empty_trucks[key] = val

    holding_trucks: dict[tuple[str, str, int], float] = {}
    for key in idx["hold_veh_index"]:
        val = float(pyo.value(model.g[key]))
        if val > eps:
            holding_trucks[key] = val

    cargo_flows: dict[tuple[str, str, str, int, int], float] = {}
    for key in idx["x_index"]:
        val = float(pyo.value(model.x[key]))
        if val > eps:
            cargo_flows[key] = val

    cargo_holds: dict[tuple[str, str, int], float] = {}
    for key in idx["h_index"]:
        val = float(pyo.value(model.h_flow[key]))
        if val > eps:
            cargo_holds[key] = val

    late_pallets = {
        cid: float(pyo.value(model.late[cid]))
        for cid in inst.commodities
        if float(pyo.value(model.late[cid])) > eps
    }
    unmet_pallets = {
        cid: float(pyo.value(model.unmet[cid]))
        for cid in inst.commodities
        if float(pyo.value(model.unmet[cid])) > eps
    }

    # Exact cost breakdown by category
    cost_hub_fixed = sum(
        inst.nodes[h].fixed_daily_cost * float(pyo.value(model.z[h])) for h in inst.hub_nodes
    )
    cost_loaded_transport = sum(
        inst.veh_loaded_cost[(v, i, j)] * val for (v, i, j, _tau), val in loaded_trucks.items()
    )
    cost_empty_repositioning = sum(
        inst.veh_empty_cost[(v, i, j)] * val for (v, i, j, _tau), val in empty_trucks.items()
    )
    cost_fleet_ownership = sum(
        inst.vehicles[v].daily_fleet_fixed_cost * val for v, val in fleet_size.items()
    )
    cost_cargo_handling = sum(
        inst.cargo_var_cost[(i, j)] * val for (_cid, i, j, _td, _ta), val in cargo_flows.items()
    )
    cost_cargo_holding = sum(
        inst.holding_cost_per_slot * val for val in cargo_holds.values()
    )
    hub_set = set(inst.hub_nodes)
    cost_hub_sortation = sum(
        inst.nodes[j].sort_cost_per_pallet * val
        for (_cid, _i, j, _td, _ta), val in cargo_flows.items()
        if j in hub_set
    )
    cost_sla_penalty = sum(
        inst.commodities[cid].late_penalty * val for cid, val in late_pallets.items()
    ) + sum(
        inst.commodities[cid].unmet_penalty * val for cid, val in unmet_pallets.items()
    )

    cost_breakdown = {
        "hub_fixed_usd": round(cost_hub_fixed, 2),
        "loaded_linehaul_usd": round(cost_loaded_transport, 2),
        "fleet_ownership_usd": round(cost_fleet_ownership, 2),
        "empty_repositioning_usd": round(cost_empty_repositioning, 2),
        "cargo_handling_usd": round(cost_cargo_handling, 2),
        "cargo_holding_usd": round(cost_cargo_holding, 2),
        "hub_sortation_usd": round(cost_hub_sortation, 2),
        "sla_penalty_usd": round(cost_sla_penalty, 2),
        "total_usd": round(obj_val, 2),
    }

    n_constraints = sum(
        len(c)
        for c in (
            model.comm_origin_con,
            model.comm_inter_con,
            model.comm_late_con,
            model.comm_dest_con,
            model.cap_vol_con,
            model.cap_wt_con,
            model.strong_forcing_con,
            model.fleet_balance_con,
            model.fleet_size_con,
            model.hub_slot_cap_con,
            model.hub_daily_cap_con,
            model.hub_veh_activation_con,
            model.spot_cap_con,
        )
    )

    model_stats = {
        "num_binary_vars": len(inst.hub_nodes),
        "num_integer_vars": len(idx["loaded_index"]),
        "num_continuous_vars": (
            len(idx["x_index"])
            + len(idx["h_index"])
            + len(idx["empty_index"])
            + len(idx["hold_veh_index"])
            + 2 * len(inst.commodities)
            + len(idx["own_vehicles"])
        ),
        "num_constraints": n_constraints,
        "num_strong_forcing_cons": len(model.strong_forcing_con),
    }

    return SSNDSolution(
        instance_name=inst.name,
        solver_name=solver_name,
        status=status,
        objective_value=round(obj_val, 2),
        lower_bound=round(lower_bound, 2) if math.isfinite(lower_bound) else float("nan"),
        mip_gap_pct=round(gap_pct, 4),
        solve_time_sec=round(solve_time_sec, 3),
        open_hubs=open_hubs,
        fleet_size=fleet_size,
        loaded_trucks=loaded_trucks,
        empty_trucks=empty_trucks,
        holding_trucks=holding_trucks,
        cargo_flows=cargo_flows,
        cargo_holds=cargo_holds,
        late_pallets=late_pallets,
        unmet_pallets=unmet_pallets,
        cost_breakdown=cost_breakdown,
        model_stats=model_stats,
    )


def solve_ssnd_exact(
    inst: SSNDInstance,
    options: SolverOptions | None = None,
    warmstart_sol: SSNDSolution | None = None,
) -> tuple[SSNDSolution, pyo.ConcreteModel]:
    """Build and solve the exact SSND MILP (or its LP relaxation) with HiGHS.

    When `warmstart_sol` is provided (e.g. from DSS-FO), integer variables (z, y) are
    initialized as a MIP start without restricting the feasible region, preserving
    100% exact global lower bounds and optimality certification.
    """
    opts = options or SolverOptions()
    t0 = time.perf_counter()
    model = build_ssnd_pyomo_model(inst, opts)

    if warmstart_sol is not None and not opts.relax_integrality:
        idx = model._ssnd_indices
        open_set = set(warmstart_sol.open_hubs)
        for h in inst.hub_nodes:
            if not model.z[h].fixed:
                model.z[h].set_value(1.0 if h in open_set else 0.0)
        for key in idx["loaded_index"]:
            model.y[key].set_value(round(warmstart_sol.loaded_trucks.get(key, 0.0)))

    solver = Highs()
    solver.config.time_limit = opts.time_limit_sec
    solver.config.mip_gap = opts.mip_rel_gap
    solver.config.stream_solver = opts.verbose
    solver.config.load_solution = False
    solver.config.warmstart = warmstart_sol is not None and not opts.relax_integrality
    solver.highs_options["mip_find_analytic_centre"] = False
    solver.highs_options["random_seed"] = 42

    res = solver.solve(model)
    elapsed = time.perf_counter() - t0

    status_str = str(res.termination_condition)
    lb = float(res.best_objective_bound) if res.best_objective_bound is not None else float("nan")
    if opts.relax_integrality and res.best_feasible_objective is not None:
        lb = float(res.best_feasible_objective)

    if res.best_feasible_objective is None:
        raise RuntimeError(
            f"HiGHS failed to find a feasible solution for {inst.name}: {status_str} (lb={lb:.2f})"
        )

    res.solution_loader.load_vars()

    sol = extract_solution(
        inst=inst,
        model=model,
        solver_name=(
            "HiGHS_LP"
            if opts.relax_integrality
            else ("HiGHS_MILP_WarmStart" if warmstart_sol is not None else "HiGHS_MILP")
        ),
        status=status_str,
        lower_bound=lb,
        solve_time_sec=elapsed,
    )
    return sol, model
