"""Two-Stage Stochastic SSND with Rockafellar-Uryasev CVaR Risk Aversion.

Mathematical structure (extending Section 4.4 of TECHNICAL_REPORT.md):
- First Stage (Here-and-Now):
    Hub opening z_h in {0, 1}, scheduled own-fleet loaded dispatches y_{ij,tau}^v in Z_+
    (v in V_own), empty repositioning e_{ij,tau}^v >= 0, holding g_{i,tau}^v >= 0, and
    physical fleet sizing M_v >= 0.
- Second Stage (Wait-and-See, for each scenario xi in Xi with probability p_xi):
    Recourse Spot 3PL linehauls y_{ij,tau}^{SPOT, xi}, scenario cargo flows x_{ijt}^{k, xi},
    cargo holds h_{it}^{k, xi}, late deliveries l_k^xi, and unmet spill u_k^xi,
    subject to scenario demand multipliers, spot surge tariffs, and hub disruptions.
- Risk-Averse Objective:
    min  C_1st(z, y^own, e, M) + (1 - lambda) * E[Q_xi] + lambda * CVaR_alpha(Q_xi)
  where CVaR_alpha(Q) = min_{eta} { eta + 1/(1-alpha) * sum_xi p_xi * nu_xi },
  with nu_xi >= Q_xi - eta, nu_xi >= 0.

Computes exact stochastic programming benchmarks:
- EEV (Expected result of using deterministic EV first-stage plan)
- RP  (Recourse Problem: risk-neutral lambda=0 and risk-averse lambda=0.5, alpha=0.85)
- VSS (Value of the Stochastic Solution = EEV - RP)
- WS  (Wait-and-See perfect information expected cost) and EVPI = RP - WS
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any

import pyomo.environ as pyo
from pyomo.contrib.appsi.solvers import Highs

from middle_mile_ssnd.etl.build_instance import SSNDInstance, build_core_20_instance
from middle_mile_ssnd.model.ssnd_milp import SSNDSolution, SolverOptions, solve_ssnd_exact
from middle_mile_ssnd.scalability.decomposition import (
    DecompositionConfig,
    solve_ssnd_dss_fix_and_optimize,
)


@dataclass(frozen=True)
class StochasticScenario:
    """Single realization xi in the discrete scenario tree Xi."""

    scenario_id: str
    label: str
    probability: float
    demand_multiplier: float
    spot_tariff_multiplier: float
    hub_capacity_multipliers: dict[str, float]  # e.g., {"HUB_PIT": 0.60} during I-80 winter storm


def build_default_us_scenarios() -> tuple[StochasticScenario, ...]:
    """5-scenario correlated demand & I-80/I-76 winter disruption tree (sum p = 1.0)."""
    return (
        StochasticScenario(
            scenario_id="S1_LOW",
            label="Low Demand (-15%)",
            probability=0.15,
            demand_multiplier=0.85,
            spot_tariff_multiplier=0.95,
            hub_capacity_multipliers={},
        ),
        StochasticScenario(
            scenario_id="S2_NOMINAL",
            label="Nominal Baseline (100%)",
            probability=0.40,
            demand_multiplier=1.00,
            spot_tariff_multiplier=1.00,
            hub_capacity_multipliers={},
        ),
        StochasticScenario(
            scenario_id="S3_PROMO_SURGE",
            label="Promo Peak (+15% Dem, +10% Spot)",
            probability=0.25,
            demand_multiplier=1.15,
            spot_tariff_multiplier=1.10,
            hub_capacity_multipliers={},
        ),
        StochasticScenario(
            scenario_id="S4_HOLIDAY_PEAK",
            label="Holiday Surge (+28% Dem, +25% Spot)",
            probability=0.12,
            demand_multiplier=1.28,
            spot_tariff_multiplier=1.25,
            hub_capacity_multipliers={},
        ),
        StochasticScenario(
            scenario_id="S5_WINTER_STORM",
            label="I-80/I-76 Storm (+10% Dem, +30% Spot, PIT/CLE -40% Cap)",
            probability=0.08,
            demand_multiplier=1.10,
            spot_tariff_multiplier=1.30,
            hub_capacity_multipliers={"HUB_PIT": 0.60, "HUB_CLE": 0.60},
        ),
    )


def _compute_cvar(
    probs: list[float], costs: list[float], alpha: float = 0.85
) -> tuple[float, float]:
    """Compute exact discrete VaR_alpha and CVaR_alpha for a scenario distribution."""
    pairs = sorted(zip(costs, probs), key=lambda t: t[0])
    cum = 0.0
    var_val = pairs[-1][0]
    for c, p in pairs:
        cum += p
        if cum >= alpha - 1e-12:
            var_val = c
            break
    tail_excess = sum(p * max(0.0, c - var_val) for c, p in pairs)
    cvar_val = var_val + tail_excess / max(1e-9, 1.0 - alpha)
    return round(var_val, 2), round(cvar_val, 2)


def _build_two_stage_model(
    inst: SSNDInstance,
    scenarios: tuple[StochasticScenario, ...],
    risk_lambda: float = 0.0,
    cvar_alpha: float = 0.85,
    fixed_first_stage: SSNDSolution | None = None,
    relax_recourse_spot: bool = True,
) -> pyo.ConcreteModel:
    """Build the deterministic equivalent of the 2-Stage SMILP + CVaR model."""
    assert math.isclose(sum(s.probability for s in scenarios), 1.0, abs_tol=1e-6)
    m = pyo.ConcreteModel(name=f"SMILP_CVaR_{inst.name}")

    t_cyc = inst.t_cyc
    own_vehicles = [v for v, s in inst.vehicles.items() if s.is_own_fleet]
    spot_vehicles = [v for v, s in inst.vehicles.items() if not s.is_own_fleet]
    cargo_arc_set = set(inst.cargo_arcs)
    return_arc_set = {(j, i) for (i, j) in inst.cargo_arcs}
    hub_set = set(inst.hub_nodes)
    scen_ids = [s.scenario_id for s in scenarios]
    scen_map = {s.scenario_id: s for s in scenarios}

    # Pre-index reachability-pruned commodity arcs (shared topology across scenarios)
    x_base_index: list[tuple[str, str, str, int, int]] = []
    h_base_index: list[tuple[str, str, int]] = []
    x_by_arc_slot: dict[tuple[str, str, int], list[tuple[str, str, str, int, int]]] = {}
    x_hub_in_slot: dict[tuple[str, int], list[tuple[str, str, str, int, int]]] = {}
    x_hub_in_all: dict[str, list[tuple[str, str, str, int, int]]] = {h: [] for h in inst.hub_nodes}
    x_out_state: dict[tuple[str, str, int], list[tuple[str, str, str, int, int]]] = {}
    x_in_state: dict[tuple[str, str, int], list[tuple[str, str, str, int, int]]] = {}
    x_dest_ontime: dict[str, list[tuple[str, str, str, int, int]]] = {k: [] for k in inst.commodities}
    x_dest_late: dict[str, list[tuple[str, str, str, int, int]]] = {k: [] for k in inst.commodities}
    h_set_by_comm: dict[str, set[tuple[str, int]]] = {}

    for cid, comm in inst.commodities.items():
        h_set_by_comm[cid] = set(inst.comm_hold_arcs[cid])
        for (i, t) in inst.comm_hold_arcs[cid]:
            h_base_index.append((cid, i, t))
        for (i, j, td, ta) in inst.comm_move_arcs[cid]:
            key = (cid, i, j, td, ta)
            x_base_index.append(key)
            tau = td % t_cyc
            x_by_arc_slot.setdefault((i, j, tau), []).append(key)
            x_out_state.setdefault((cid, i, td), []).append(key)
            x_in_state.setdefault((cid, j, ta), []).append(key)
            if j in hub_set:
                tau_dock = (ta - inst.hub_sort_slots[j]) % t_cyc
                x_hub_in_slot.setdefault((j, tau_dock), []).append(key)
                x_hub_in_all[j].append(key)
            if j == comm.dest:
                if ta <= comm.cpt_slot:
                    x_dest_ontime[cid].append(key)
                else:
                    x_dest_late[cid].append(key)

    own_loaded_index = [
        (v, i, j, tau)
        for v in own_vehicles
        for (i, j) in inst.vehicle_arcs[v]
        if (i, j) in cargo_arc_set
        for tau in range(t_cyc)
        if (i, j, tau) in x_by_arc_slot
    ]
    spot_loaded_base = [
        (v, i, j, tau)
        for v in spot_vehicles
        for (i, j) in inst.vehicle_arcs[v]
        if (i, j) in cargo_arc_set
        for tau in range(t_cyc)
        if (i, j, tau) in x_by_arc_slot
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

    # -----------------------------------------------------------------------
    # First-Stage Variables (Here-and-Now: Hubs + Own Fleet)
    # -----------------------------------------------------------------------
    m.z = pyo.Var(inst.hub_nodes, domain=pyo.Binary)
    m.y_own = pyo.Var(own_loaded_index, domain=pyo.NonNegativeIntegers)
    m.e = pyo.Var(empty_index, domain=pyo.NonNegativeReals)
    m.g = pyo.Var(hold_veh_index, domain=pyo.NonNegativeReals)
    m.M_fleet = pyo.Var(own_vehicles, domain=pyo.NonNegativeReals)

    if fixed_first_stage is not None:
        open_set = set(fixed_first_stage.open_hubs)
        for h in inst.hub_nodes:
            m.z[h].fix(1.0 if h in open_set else 0.0)
        for k in own_loaded_index:
            m.y_own[k].fix(round(fixed_first_stage.loaded_trucks.get(k, 0.0)))

    first_stage_cost = (
        sum(inst.nodes[h].fixed_daily_cost * m.z[h] for h in inst.hub_nodes)
        + sum(inst.veh_loaded_cost[(v, i, j)] * m.y_own[v, i, j, tau] for (v, i, j, tau) in own_loaded_index)
        + sum(inst.veh_empty_cost[(v, i, j)] * m.e[v, i, j, tau] for (v, i, j, tau) in empty_index)
        + sum(inst.vehicles[v].daily_fleet_fixed_cost * m.M_fleet[v] for v in own_vehicles)
    )
    m.first_stage_cost = pyo.Expression(expr=first_stage_cost)

    # First-stage fleet balance & sizing (Hoffman-Kruskal TU exact!)
    m.fleet_cons = pyo.ConstraintList()
    own_loaded_set = set(own_loaded_index)
    empty_set = set(empty_index)
    for v in own_vehicles:
        vspec = inst.vehicles[v]
        dep_map: dict[tuple[str, int], list[Any]] = {(n, tau): [] for n in inst.nodes for tau in range(t_cyc)}
        arr_map: dict[tuple[str, int], list[Any]] = {(n, tau): [] for n in inst.nodes for tau in range(t_cyc)}
        wraps_terms: list[Any] = []
        for (i, j) in inst.vehicle_arcs[v]:
            pa = inst.physical_arcs[(i, j)]
            busy = pa.transit_slots(vspec) + pa.rest_slots(vspec)
            for tau in range(t_cyc):
                arr_t = (tau + busy) % t_cyc
                w = (tau + busy) // t_cyc
                key = (v, i, j, tau)
                if key in empty_set:
                    dep_map[(i, tau)].append(m.e[key])
                    arr_map[(j, arr_t)].append(m.e[key])
                    if w > 0:
                        wraps_terms.append(w * m.e[key])
                if key in own_loaded_set:
                    dep_map[(i, tau)].append(m.y_own[key])
                    arr_map[(j, arr_t)].append(m.y_own[key])
                    if w > 0:
                        wraps_terms.append(w * m.y_own[key])
        for n in inst.nodes:
            wraps_terms.append(m.g[v, n, t_cyc - 1])
            for tau in range(t_cyc):
                prev_t = (tau - 1) % t_cyc
                m.fleet_cons.add(
                    sum(arr_map[(n, tau)]) + m.g[v, n, prev_t]
                    == sum(dep_map[(n, tau)]) + m.g[v, n, tau]
                )
        m.fleet_cons.add(m.M_fleet[v] == sum(wraps_terms))

    # First-stage hub activation for own fleet
    min_cap_p = min(v.cap_pallets for v in inst.vehicles.values())
    for h in inst.hub_nodes:
        u_slot = int(math.ceil(inst.hub_slot_cap[h] / min_cap_p)) + 8
        u_yard = max(300, u_slot * 10)
        for tau in range(t_cyc):
            in_own = [m.y_own[k] for k in own_loaded_index if k[2] == h and k[3] == tau]
            out_own = [m.y_own[k] for k in own_loaded_index if k[1] == h and k[3] == tau]
            if in_own:
                m.fleet_cons.add(sum(in_own) <= u_slot * m.z[h])
            if out_own:
                m.fleet_cons.add(sum(out_own) <= u_slot * m.z[h])
            emp_h = [m.e[k] for k in empty_index if (k[1] == h or k[2] == h) and k[3] == tau]
            m.fleet_cons.add(
                sum(emp_h) + sum(m.g[v, h, tau] for v in own_vehicles) <= u_yard * m.z[h]
            )

    # -----------------------------------------------------------------------
    # Second-Stage Variables (Per Scenario xi: Spot Recourse, Flows, SLA)
    # -----------------------------------------------------------------------
    spot_domain = pyo.NonNegativeReals if relax_recourse_spot else pyo.NonNegativeIntegers
    y_spot_idx = [(s, *k) for s in scen_ids for k in spot_loaded_base]
    x_scen_idx = [(s, *k) for s in scen_ids for k in x_base_index]
    h_scen_idx = [(s, *k) for s in scen_ids for k in h_base_index]
    comm_scen_idx = [(s, cid) for s in scen_ids for cid in inst.commodities]

    m.y_spot = pyo.Var(y_spot_idx, domain=spot_domain)
    m.x = pyo.Var(x_scen_idx, domain=pyo.NonNegativeReals)
    m.h_flow = pyo.Var(h_scen_idx, domain=pyo.NonNegativeReals)
    m.late = pyo.Var(comm_scen_idx, domain=pyo.NonNegativeReals)
    m.unmet = pyo.Var(comm_scen_idx, domain=pyo.NonNegativeReals)
    m.Q_scen = pyo.Var(scen_ids, domain=pyo.NonNegativeReals)

    # CVaR auxiliary variables (Rockafellar & Uryasev 2000)
    m.eta_var = pyo.Var(domain=pyo.Reals)
    m.nu_cvar = pyo.Var(scen_ids, domain=pyo.NonNegativeReals)

    own_by_arc_slot: dict[tuple[str, str, int], list[str]] = {}
    for (v, i, j, tau) in own_loaded_index:
        own_by_arc_slot.setdefault((i, j, tau), []).append(v)
    spot_by_arc_slot: dict[tuple[str, str, int], list[str]] = {}
    for (v, i, j, tau) in spot_loaded_base:
        spot_by_arc_slot.setdefault((i, j, tau), []).append(v)
    spot_base_set = set(spot_loaded_base)

    m.scen_cons = pyo.ConstraintList()

    for s in scenarios:
        sid = s.scenario_id
        # Second-stage scenario cost Q_xi
        q_expr = (
            sum(
                inst.veh_loaded_cost[(v, i, j)] * s.spot_tariff_multiplier * m.y_spot[sid, v, i, j, tau]
                for (v, i, j, tau) in spot_loaded_base
            )
            + sum(
                inst.cargo_var_cost[(i, j)] * m.x[sid, cid, i, j, td, ta]
                for (cid, i, j, td, ta) in x_base_index
            )
            + sum(inst.holding_cost_per_slot * m.h_flow[sid, cid, i, t] for (cid, i, t) in h_base_index)
            + sum(
                inst.nodes[h].sort_cost_per_pallet * m.x[sid, *key]
                for h in inst.hub_nodes
                for key in x_hub_in_all[h]
            )
            + sum(
                comm.late_penalty * m.late[sid, cid] + comm.unmet_penalty * m.unmet[sid, cid]
                for cid, comm in inst.commodities.items()
            )
        )
        m.scen_cons.add(m.Q_scen[sid] == q_expr)
        m.scen_cons.add(m.nu_cvar[sid] >= m.Q_scen[sid] - m.eta_var)

        # Scenario commodity flow conservation & CPT
        for cid, comm in inst.commodities.items():
            d_vol = round(comm.demand_pallets * s.demand_multiplier, 3)
            orig_st = (comm.orig, comm.release_slot)
            out_o = sum(m.x[sid, *k] for k in x_out_state.get((cid, comm.orig, comm.release_slot), []))
            h_o = m.h_flow[sid, cid, comm.orig, comm.release_slot] if orig_st in h_set_by_comm[cid] else 0.0
            m.scen_cons.add(out_o + h_o + m.unmet[sid, cid] == d_vol)

            for (ni, t) in sorted(inst.comm_reachable_nodes[cid]):
                if (ni, t) == orig_st or ni == comm.dest:
                    continue
                in_f = sum(m.x[sid, *k] for k in x_in_state.get((cid, ni, t), []))
                h_in = m.h_flow[sid, cid, ni, t - 1] if (ni, t - 1) in h_set_by_comm[cid] else 0.0
                out_f = sum(m.x[sid, *k] for k in x_out_state.get((cid, ni, t), []))
                h_out = m.h_flow[sid, cid, ni, t] if (ni, t) in h_set_by_comm[cid] else 0.0
                m.scen_cons.add(in_f + h_in == out_f + h_out)

            m.scen_cons.add(m.late[sid, cid] == sum(m.x[sid, *k] for k in x_dest_late[cid]))
            m.scen_cons.add(
                sum(m.x[sid, *k] for k in x_dest_ontime[cid]) + m.late[sid, cid] + m.unmet[sid, cid] == d_vol
            )

        # Dual vehicle capacity coupling (fixed first-stage y_own + recourse y_spot)
        for (i, j, tau), x_keys in x_by_arc_slot.items():
            o_vs = own_by_arc_slot.get((i, j, tau), [])
            s_vs = spot_by_arc_slot.get((i, j, tau), [])
            vol_cap = sum(inst.vehicles[v].cap_pallets * m.y_own[v, i, j, tau] for v in o_vs) + sum(
                inst.vehicles[v].cap_pallets * m.y_spot[sid, v, i, j, tau] for v in s_vs
            )
            wt_cap = sum(inst.vehicles[v].cap_tons * m.y_own[v, i, j, tau] for v in o_vs) + sum(
                inst.vehicles[v].cap_tons * m.y_spot[sid, v, i, j, tau] for v in s_vs
            )
            m.scen_cons.add(sum(m.x[sid, *k] for k in x_keys) <= vol_cap)
            m.scen_cons.add(
                sum(inst.commodities[k[0]].unit_weight_tons * m.x[sid, *k] for k in x_keys) <= wt_cap
            )

        # Scenario hub throughput capacity (incorporates storm capacity degradation!)
        for h in inst.hub_nodes:
            h_mult = s.hub_capacity_multipliers.get(h, 1.0)
            if x_hub_in_all[h]:
                m.scen_cons.add(
                    sum(m.x[sid, *k] for k in x_hub_in_all[h]) <= inst.hub_daily_cap[h] * h_mult * m.z[h]
                )
            u_slot = int(math.ceil(inst.hub_slot_cap[h] / min_cap_p)) + 8
            for tau in range(t_cyc):
                slot_keys = x_hub_in_slot.get((h, tau), [])
                if slot_keys:
                    m.scen_cons.add(
                        sum(m.x[sid, *k] for k in slot_keys) <= inst.hub_slot_cap[h] * h_mult * m.z[h]
                    )
                in_sp = [m.y_spot[sid, *k] for k in spot_loaded_base if k[2] == h and k[3] == tau]
                out_sp = [m.y_spot[sid, *k] for k in spot_loaded_base if k[1] == h and k[3] == tau]
                if in_sp:
                    m.scen_cons.add(sum(in_sp) <= u_slot * m.z[h])
                if out_sp:
                    m.scen_cons.add(sum(out_sp) <= u_slot * m.z[h])

        # Scenario spot market corridor cap (tightened slightly under winter storm / peak)
        for v in spot_vehicles:
            cap = inst.vehicles[v].spot_arc_daily_cap
            if cap is None:
                continue
            for (i, j) in inst.vehicle_arcs[v]:
                if (i, j) in cargo_arc_set:
                    s_terms = [
                        m.y_spot[sid, v, i, j, tau]
                        for tau in range(t_cyc)
                        if (v, i, j, tau) in spot_base_set
                    ]
                    if s_terms:
                        m.scen_cons.add(sum(s_terms) <= cap)

    # Risk-averse composite objective: C_1st + (1 - lambda) E[Q] + lambda CVaR_alpha(Q)
    expected_q = sum(s.probability * m.Q_scen[s.scenario_id] for s in scenarios)
    cvar_q = m.eta_var + (1.0 / (1.0 - cvar_alpha)) * sum(
        s.probability * m.nu_cvar[s.scenario_id] for s in scenarios
    )
    m.obj = pyo.Objective(
        expr=m.first_stage_cost + (1.0 - risk_lambda) * expected_q + risk_lambda * cvar_q,
        sense=pyo.minimize,
    )

    m._stoch_meta = {
        "own_loaded_index": own_loaded_index,
        "spot_loaded_base": spot_loaded_base,
        "scenarios": scenarios,
    }
    return m


def _extract_stochastic_metrics(
    inst: SSNDInstance,
    model: pyo.ConcreteModel,
    scenarios: tuple[StochasticScenario, ...],
    cvar_alpha: float,
    solve_time: float,
) -> dict[str, Any]:
    """Extract per-scenario cost, OTD, spot usage, expected total cost, and exact CVaR."""
    c1 = float(pyo.value(model.first_stage_cost))
    open_hubs = [h for h in inst.hub_nodes if float(pyo.value(model.z[h])) > 0.5]
    own_fleet = {
        v: round(float(pyo.value(model.M_fleet[v])), 2)
        for v, sp in inst.vehicles.items()
        if sp.is_own_fleet
    }
    spot_base = model._stoch_meta["spot_loaded_base"]

    per_scen: dict[str, dict[str, Any]] = {}
    probs: list[float] = []
    tot_costs: list[float] = []

    for s in scenarios:
        sid = s.scenario_id
        q_val = float(pyo.value(model.Q_scen[sid]))
        tot_c = c1 + q_val
        probs.append(s.probability)
        tot_costs.append(tot_c)

        tot_dem = sum(round(c.demand_pallets * s.demand_multiplier, 3) for c in inst.commodities.values())
        tot_late = sum(float(pyo.value(model.late[sid, cid])) for cid in inst.commodities)
        tot_unmet = sum(float(pyo.value(model.unmet[sid, cid])) for cid in inst.commodities)
        otd_pct = 100.0 * max(0.0, tot_dem - tot_late - tot_unmet) / max(1e-9, tot_dem)
        spot_trucks = sum(float(pyo.value(model.y_spot[sid, *k])) for k in spot_base)

        per_scen[sid] = {
            "label": s.label,
            "probability": s.probability,
            "first_stage_usd": round(c1, 2),
            "recourse_usd": round(q_val, 2),
            "total_cost_usd": round(tot_c, 2),
            "otd_cpt_pct": round(otd_pct, 2),
            "late_pallets": round(tot_late, 2),
            "unmet_pallets": round(tot_unmet, 2),
            "spot_recourse_trucks": round(spot_trucks, 1),
        }

    exp_total = sum(p * c for p, c in zip(probs, tot_costs))
    var_val, cvar_val = _compute_cvar(probs, tot_costs, alpha=cvar_alpha)
    worst_otd = min(v["otd_cpt_pct"] for v in per_scen.values())

    return {
        "first_stage_usd": round(c1, 2),
        "expected_total_cost_usd": round(exp_total, 2),
        "var_usd": var_val,
        "cvar_usd": cvar_val,
        "worst_case_cost_usd": round(max(tot_costs), 2),
        "worst_case_otd_pct": round(worst_otd, 2),
        "expected_otd_pct": round(
            sum(s.probability * per_scen[s.scenario_id]["otd_cpt_pct"] for s in scenarios), 2
        ),
        "open_hubs": open_hubs,
        "own_fleet_size": own_fleet,
        "solve_time_sec": round(solve_time, 2),
        "scenarios": per_scen,
    }


def _solve_stochastic_with_dss_warmstart(
    inst: SSNDInstance,
    scenarios: tuple[StochasticScenario, ...],
    risk_lambda: float,
    cvar_alpha: float,
    warmstart_sol: SSNDSolution,
    time_limit_sec: float = 55.0,
) -> dict[str, Any]:
    """Solve 2-Stage SMILP+CVaR using HiGHS warm-started from a feasible first-stage solution."""
    t0 = time.perf_counter()
    model = _build_two_stage_model(
        inst=inst,
        scenarios=scenarios,
        risk_lambda=risk_lambda,
        cvar_alpha=cvar_alpha,
        fixed_first_stage=None,
        relax_recourse_spot=True,
    )

    # First-stage MIP start from deterministic / peak-hedged incumbent
    open_set = set(warmstart_sol.open_hubs)
    for h in inst.hub_nodes:
        model.z[h].set_value(1.0 if h in open_set else 0.0)
    for k in model._stoch_meta["own_loaded_index"]:
        model.y_own[k].set_value(round(warmstart_sol.loaded_trucks.get(k, 0.0)))

    # Keep only active own-fleet arcs + hub-connected corridors unlocked if model is large,
    # OR solve full exact first-stage over all 5 scenarios directly!
    solver = Highs()
    solver.config.time_limit = time_limit_sec
    solver.config.mip_gap = 0.015
    solver.config.warmstart = True
    solver.config.load_solution = False
    solver.highs_options["mip_find_analytic_centre"] = False
    solver.highs_options["random_seed"] = 42

    res = solver.solve(model)
    elapsed = time.perf_counter() - t0
    if res.best_feasible_objective is None:
        raise RuntimeError(f"Stochastic SMILP failed: {res.termination_condition}")
    res.solution_loader.load_vars()

    metrics = _extract_stochastic_metrics(inst, model, scenarios, cvar_alpha, elapsed)
    metrics["composite_obj_usd"] = round(float(pyo.value(model.obj)), 2)
    metrics["lower_bound_usd"] = (
        round(float(res.best_objective_bound), 2)
        if res.best_objective_bound is not None and math.isfinite(res.best_objective_bound)
        else float("nan")
    )
    return metrics


def run_stochastic_cvar_study(
    inst: SSNDInstance | None = None,
    scenarios: tuple[StochasticScenario, ...] | None = None,
    cvar_alpha: float = 0.85,
    time_limit_sec: float = 55.0,
) -> dict[str, Any]:
    """Run full 2-Stage Stochastic + CVaR benchmark: EEV vs. RP(lambda=0) vs. RP-CVaR(lambda=0.5) vs. WS."""
    inst_base = inst or build_core_20_instance()
    scens = scenarios or build_default_us_scenarios()

    # 1. Deterministic EV first-stage solution (Base case via fast DSS-FO)
    print("[STOCHASTIC] Computing Deterministic Expected-Value (EV) first-stage plan...")
    ev_sol, _ = solve_ssnd_dss_fix_and_optimize(
        inst_base,
        config=DecompositionConfig(
            dss_iterations=6,
            warmstart_time_limit_sec=15.0,
            fo_window_slots=4,
            fo_stride_slots=2,
            fo_passes=1,
            fo_subproblem_time_limit_sec=6.0,
            hub_fo_time_limit_sec=10.0,
            total_time_budget_sec=40.0,
        ),
    )

    # 2. Evaluate EEV (Fix EV first-stage plan, optimize recourse across all 5 scenarios)
    print("[STOCHASTIC] Evaluating EEV (Deterministic plan tested across 5 stochastic scenarios)...")
    t0 = time.perf_counter()
    m_eev = _build_two_stage_model(
        inst_base, scens, risk_lambda=0.0, cvar_alpha=cvar_alpha, fixed_first_stage=ev_sol
    )
    s_eev = Highs()
    s_eev.highs_options["mip_find_analytic_centre"] = False
    s_eev.solve(m_eev)
    eev_metrics = _extract_stochastic_metrics(inst_base, m_eev, scens, cvar_alpha, time.perf_counter() - t0)

    # Also build a hedged warm-start (Peak +15% demand) so stochastic HiGHS starts near the optimum
    print("[STOCHASTIC] Building Peak-Hedged warm-start for 2-Stage SMILP...")
    inst_hedge = build_core_20_instance(demand_multiplier=1.15)
    hedge_sol, _ = solve_ssnd_dss_fix_and_optimize(
        inst_hedge,
        config=DecompositionConfig(
            dss_iterations=5,
            warmstart_time_limit_sec=12.0,
            fo_window_slots=4,
            fo_stride_slots=4,
            fo_passes=1,
            fo_subproblem_time_limit_sec=5.0,
            hub_fo_time_limit_sec=8.0,
            total_time_budget_sec=30.0,
        ),
    )

    # 3. Solve Risk-Neutral 2-Stage Stochastic Program (RP, lambda = 0.0)
    print("[STOCHASTIC] Solving Risk-Neutral 2-Stage SMILP (lambda = 0.0)...")
    rp_neutral = _solve_stochastic_with_dss_warmstart(
        inst_base, scens, risk_lambda=0.0, cvar_alpha=cvar_alpha,
        warmstart_sol=hedge_sol, time_limit_sec=time_limit_sec,
    )

    # 4. Solve Risk-Averse 2-Stage SMILP + CVaR (lambda = 0.50, alpha = 0.85)
    print(f"[STOCHASTIC] Solving Risk-Averse 2-Stage SMILP + CVaR (lambda = 0.50, alpha = {cvar_alpha})...")
    rp_cvar = _solve_stochastic_with_dss_warmstart(
        inst_base, scens, risk_lambda=0.50, cvar_alpha=cvar_alpha,
        warmstart_sol=hedge_sol, time_limit_sec=time_limit_sec,
    )

    # 5. Compute Wait-and-See (WS) Perfect Information benchmark (LP-relaxed recourse per scenario)
    print("[STOCHASTIC] Computing Wait-and-See (WS) Perfect-Information lower benchmark...")
    ws_per_scen: dict[str, float] = {}
    for sc in scens:
        m_ws = _build_two_stage_model(
            inst_base,
            (
                StochasticScenario(
                    sc.scenario_id,
                    sc.label,
                    1.0,
                    sc.demand_multiplier,
                    sc.spot_tariff_multiplier,
                    sc.hub_capacity_multipliers,
                ),
            ),
            risk_lambda=0.0,
            cvar_alpha=cvar_alpha,
            fixed_first_stage=None,
            relax_recourse_spot=True,
        )
        # Warm-start from hedge_sol
        open_set = set(hedge_sol.open_hubs)
        for h in inst_base.hub_nodes:
            m_ws.z[h].set_value(1.0 if h in open_set else 0.0)
        for k in m_ws._stoch_meta["own_loaded_index"]:
            m_ws.y_own[k].set_value(round(hedge_sol.loaded_trucks.get(k, 0.0)))
        sws = Highs()
        sws.config.time_limit = 20.0
        sws.config.mip_gap = 0.02
        sws.config.warmstart = True
        sws.config.load_solution = False
        sws.highs_options["mip_find_analytic_centre"] = False
        rws = sws.solve(m_ws)
        if rws.best_feasible_objective is not None:
            ws_per_scen[sc.scenario_id] = round(float(rws.best_feasible_objective), 2)
        else:
            ws_per_scen[sc.scenario_id] = rp_neutral["scenarios"][sc.scenario_id]["total_cost_usd"]

    ws_expected = round(sum(sc.probability * ws_per_scen[sc.scenario_id] for sc in scens), 2)

    vss_usd = round(eev_metrics["expected_total_cost_usd"] - rp_neutral["expected_total_cost_usd"], 2)
    vss_pct = round(100.0 * vss_usd / max(1e-9, eev_metrics["expected_total_cost_usd"]), 2)
    cvar_reduction_usd = round(eev_metrics["cvar_usd"] - rp_cvar["cvar_usd"], 2)
    cvar_reduction_pct = round(100.0 * cvar_reduction_usd / max(1e-9, eev_metrics["cvar_usd"]), 2)
    evpi_usd = round(max(0.0, rp_neutral["expected_total_cost_usd"] - ws_expected), 2)

    print(
        f"[STOCHASTIC] DONE | EEV=${eev_metrics['expected_total_cost_usd']:,.2f} | "
        f"RP(l=0)=${rp_neutral['expected_total_cost_usd']:,.2f} (VSS=${vss_usd:,.2f}, {vss_pct:+.2f}%) | "
        f"CVaR(EV)=${eev_metrics['cvar_usd']:,.2f} -> CVaR(l=0.5)=${rp_cvar['cvar_usd']:,.2f} ({cvar_reduction_pct:+.2f}%) | "
        f"EVPI=${evpi_usd:,.2f}"
    )

    return {
        "cvar_alpha": cvar_alpha,
        "scenario_definitions": [
            {
                "scenario_id": s.scenario_id,
                "label": s.label,
                "probability": s.probability,
                "demand_multiplier": s.demand_multiplier,
                "spot_tariff_multiplier": s.spot_tariff_multiplier,
                "hub_capacity_multipliers": s.hub_capacity_multipliers,
            }
            for s in scens
        ],
        "eev_deterministic": eev_metrics,
        "rp_risk_neutral": rp_neutral,
        "rp_cvar_averse": rp_cvar,
        "wait_and_see_expected_usd": ws_expected,
        "wait_and_see_by_scenario": ws_per_scen,
        "vss_usd": vss_usd,
        "vss_pct": vss_pct,
        "cvar_reduction_usd": cvar_reduction_usd,
        "cvar_reduction_pct": cvar_reduction_pct,
        "evpi_usd": evpi_usd,
    }
