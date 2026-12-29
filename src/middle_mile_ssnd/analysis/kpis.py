"""KPI evaluation and independent mathematical feasibility auditing for SSND solutions.

Computes all mandatory operational KPIs:
- Total cost ($/day), unit cost ($/pallet), and $/ton-km (both direct O-D & routed)
- Vehicle-km-weighted average Load Factor (volume % and weight %)
- Exact flow decomposition into Direct Injection vs. 1-Hop vs. 2+-Hop Multi-Hub
- Empty Miles % (total network and own-fleet-only)
- CPT On-Time Delivery (OTD %), Late %, and Unmet %
- Hub utilization (daily & peak slot), Fleet Mix, Solver wall-time & MIP Gap
- Independent constraint-by-constraint feasibility and FMCSA HOS compliance audit
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from middle_mile_ssnd.etl.build_instance import SSNDInstance
from middle_mile_ssnd.model.ssnd_milp import SSNDSolution


@dataclass
class AuditReport:
    """Result of independent post-solve mathematical feasibility & HOS verification."""

    passed: bool
    max_comm_balance_err: float
    max_vol_cap_err: float
    max_wt_cap_err: float
    max_fleet_balance_err: float
    max_fleet_size_err: float
    max_hub_cap_err: float
    closed_hub_violations: int
    hos_violations: int
    spot_cap_violations: int
    max_integrality_err: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "max_comm_balance_err": round(self.max_comm_balance_err, 8),
            "max_vol_cap_err": round(self.max_vol_cap_err, 8),
            "max_wt_cap_err": round(self.max_wt_cap_err, 8),
            "max_fleet_balance_err": round(self.max_fleet_balance_err, 8),
            "max_fleet_size_err": round(self.max_fleet_size_err, 8),
            "max_hub_cap_err": round(self.max_hub_cap_err, 8),
            "closed_hub_violations": self.closed_hub_violations,
            "hos_violations": self.hos_violations,
            "spot_cap_violations": self.spot_cap_violations,
            "max_integrality_err": round(self.max_integrality_err, 8),
        }


def decompose_commodity_hops(
    inst: SSNDInstance, sol: SSNDSolution
) -> dict[str, float]:
    """Exact DAG path decomposition of commodity flows into Direct vs. 1-Hop vs. 2+-Hop."""
    eps = 1e-6
    direct_pallets = 0.0
    one_hop_pallets = 0.0
    two_plus_hop_pallets = 0.0

    # Group active move and hold edges per commodity
    moves_by_c: dict[str, dict[tuple[str, int], list[list[Any]]]] = defaultdict(lambda: defaultdict(list))
    holds_by_c: dict[str, dict[tuple[str, int], float]] = defaultdict(dict)

    for (cid, i, j, td, ta), flow in sol.cargo_flows.items():
        if flow > eps:
            moves_by_c[cid][(i, td)].append([j, ta, flow])

    for (cid, i, t), flow in sol.cargo_holds.items():
        if flow > eps:
            holds_by_c[cid][(i, t)] = flow

    for cid, comm in inst.commodities.items():
        start = (comm.orig, comm.release_slot)
        dest = comm.dest
        c_moves = moves_by_c.get(cid, {})
        c_holds = holds_by_c.get(cid, {})

        # Greedy bottleneck extraction on the strictly acyclic space-time DAG
        guard = 0
        while guard < 10_000:
            guard += 1
            # DFS from start to any (dest, t) using positive residual edges
            stack: list[tuple[tuple[str, int], list[tuple[str, Any]]]] = [(start, [])]
            found_path: list[tuple[str, Any]] | None = None
            visited_in_dfs: set[tuple[str, int]] = set()

            while stack:
                state, path = stack.pop()
                if state[0] == dest:
                    found_path = path
                    break
                if state in visited_in_dfs:
                    continue
                visited_in_dfs.add(state)

                # Explore move edges
                for edge in c_moves.get(state, []):
                    if edge[2] > eps:
                        stack.append(((edge[0], edge[1]), path + [("move", edge)]))

                # Explore hold edge
                h_flow = c_holds.get(state, 0.0)
                if h_flow > eps:
                    stack.append(((state[0], state[1] + 1), path + [("hold", state)]))

            if not found_path:
                break

            # Bottleneck flow along extracted path
            bn = min(
                item[2] if kind == "move" else c_holds[item]
                for kind, item in found_path
            )
            if bn <= eps:
                break

            move_legs = 0
            for kind, item in found_path:
                if kind == "move":
                    item[2] -= bn
                    move_legs += 1
                else:
                    c_holds[item] -= bn

            if move_legs == 1:
                direct_pallets += bn
            elif move_legs == 2:
                one_hop_pallets += bn
            elif move_legs >= 3:
                two_plus_hop_pallets += bn

    total_deliv = direct_pallets + one_hop_pallets + two_plus_hop_pallets
    denom = max(1e-9, total_deliv)
    return {
        "direct_injection_pallets": round(direct_pallets, 2),
        "one_hop_pallets": round(one_hop_pallets, 2),
        "two_plus_hop_pallets": round(two_plus_hop_pallets, 2),
        "direct_injection_pct": round(100.0 * direct_pallets / denom, 2),
        "one_hop_pct": round(100.0 * one_hop_pallets / denom, 2),
        "two_plus_hop_pct": round(100.0 * two_plus_hop_pallets / denom, 2),
        "total_multihop_pct": round(100.0 * (one_hop_pallets + two_plus_hop_pallets) / denom, 2),
    }


def audit_solution(inst: SSNDInstance, sol: SSNDSolution, tol: float = 1e-4) -> AuditReport:
    """Independently verify every mathematical constraint and FMCSA HOS rule."""
    t_cyc = inst.t_cyc
    open_hub_set = set(sol.open_hubs)
    hub_set = set(inst.hub_nodes)

    # 1. Commodity conservation & SLA balance
    max_comm_err = 0.0
    in_flow: dict[tuple[str, str, int], float] = defaultdict(float)
    out_flow: dict[tuple[str, str, int], float] = defaultdict(float)
    dest_ontime: dict[str, float] = defaultdict(float)
    dest_late: dict[str, float] = defaultdict(float)

    for (cid, i, j, td, ta), val in sol.cargo_flows.items():
        out_flow[(cid, i, td)] += val
        in_flow[(cid, j, ta)] += val
        comm = inst.commodities[cid]
        if j == comm.dest:
            if ta <= comm.cpt_slot:
                dest_ontime[cid] += val
            else:
                dest_late[cid] += val

    for (cid, i, t), val in sol.cargo_holds.items():
        out_flow[(cid, i, t)] += val
        in_flow[(cid, i, t + 1)] += val

    for cid, comm in inst.commodities.items():
        unmet = sol.unmet_pallets.get(cid, 0.0)
        late = sol.late_pallets.get(cid, 0.0)
        orig_err = abs(out_flow[(cid, comm.orig, comm.release_slot)] + unmet - comm.demand_pallets)
        late_err = abs(late - dest_late[cid])
        dest_err = abs(dest_ontime[cid] + late + unmet - comm.demand_pallets)
        max_comm_err = max(max_comm_err, orig_err, late_err, dest_err)

        for (ni, t) in inst.comm_reachable_nodes[cid]:
            if (ni, t) == (comm.orig, comm.release_slot) or ni == comm.dest:
                continue
            err = abs(in_flow[(cid, ni, t)] - out_flow[(cid, ni, t)])
            max_comm_err = max(max_comm_err, err)

    # 2. Dual vehicle capacity (volume & weight)
    arc_vol_used: dict[tuple[str, str, int], float] = defaultdict(float)
    arc_wt_used: dict[tuple[str, str, int], float] = defaultdict(float)
    for (cid, i, j, td, _ta), val in sol.cargo_flows.items():
        tau = td % t_cyc
        arc_vol_used[(i, j, tau)] += val
        arc_wt_used[(i, j, tau)] += val * inst.commodities[cid].unit_weight_tons

    arc_vol_cap: dict[tuple[str, str, int], float] = defaultdict(float)
    arc_wt_cap: dict[tuple[str, str, int], float] = defaultdict(float)
    hos_violations = 0
    spot_counts: dict[tuple[str, str, str], float] = defaultdict(float)

    for (v, i, j, tau), cnt in sol.loaded_trucks.items():
        vspec = inst.vehicles[v]
        pa = inst.physical_arcs[(i, j)]
        if not pa.is_vehicle_eligible(vspec):
            hos_violations += 1
        arc_vol_cap[(i, j, tau)] += vspec.cap_pallets * cnt
        arc_wt_cap[(i, j, tau)] += vspec.cap_tons * cnt
        if not vspec.is_own_fleet:
            spot_counts[(v, i, j)] += cnt

    for (v, i, j, _tau), cnt in sol.empty_trucks.items():
        if cnt > tol and not inst.physical_arcs[(i, j)].is_vehicle_eligible(inst.vehicles[v]):
            hos_violations += 1

    max_vol_err = max(
        (max(0.0, used - arc_vol_cap[k]) for k, used in arc_vol_used.items()),
        default=0.0,
    )
    max_wt_err = max(
        (max(0.0, used - arc_wt_cap[k]) for k, used in arc_wt_used.items()),
        default=0.0,
    )

    spot_cap_violations = 0
    for (v, i, j), total_cnt in spot_counts.items():
        cap = inst.vehicles[v].spot_arc_daily_cap
        if cap is not None and total_cnt > cap + tol:
            spot_cap_violations += 1

    # 3. Periodic fleet flow conservation & Little's Law / Midnight-cut fleet sizing
    max_fleet_bal_err = 0.0
    max_fleet_size_err = 0.0
    for v, vspec in inst.vehicles.items():
        if not vspec.is_own_fleet:
            continue
        in_v: dict[tuple[str, int], float] = defaultdict(float)
        out_v: dict[tuple[str, int], float] = defaultdict(float)
        midnight_cut = 0.0
        total_busy_slot_units = 0.0

        for src_dict in (sol.loaded_trucks, sol.empty_trucks):
            for (vid, i, j, tau), cnt in src_dict.items():
                if vid != v:
                    continue
                pa = inst.physical_arcs[(i, j)]
                busy = pa.transit_slots(vspec) + pa.rest_slots(vspec)
                arr_tau = (tau + busy) % t_cyc
                wraps = (tau + busy) // t_cyc
                out_v[(i, tau)] += cnt
                in_v[(j, arr_tau)] += cnt
                midnight_cut += wraps * cnt
                total_busy_slot_units += busy * cnt

        for (vid, n, tau), cnt in sol.holding_trucks.items():
            if vid != v:
                continue
            out_v[(n, tau)] += cnt
            in_v[(n, (tau + 1) % t_cyc)] += cnt
            if tau == t_cyc - 1:
                midnight_cut += cnt
            total_busy_slot_units += cnt

        for n in inst.nodes:
            for tau in range(t_cyc):
                err = abs(in_v[(n, tau)] - out_v[(n, tau)])
                max_fleet_bal_err = max(max_fleet_bal_err, err)

        little_m = total_busy_slot_units / t_cyc
        reported_m = sol.fleet_size.get(v, 0.0)
        max_fleet_size_err = max(
            max_fleet_size_err,
            abs(reported_m - midnight_cut),
            abs(reported_m - little_m),
        )

    # 4. Hub capacities & closed-hub checks
    hub_daily_used: dict[str, float] = defaultdict(float)
    hub_slot_used: dict[tuple[str, int], float] = defaultdict(float)
    closed_hub_violations = 0

    for (_cid, _i, j, _td, ta), val in sol.cargo_flows.items():
        if j in hub_set and val > tol:
            hub_daily_used[j] += val
            tau_dock = (ta - inst.hub_sort_slots[j]) % t_cyc
            hub_slot_used[(j, tau_dock)] += val
            if j not in open_hub_set:
                closed_hub_violations += 1

    for (_v, i, j, _tau), cnt in list(sol.loaded_trucks.items()) + list(sol.empty_trucks.items()):
        if cnt > tol:
            if (i in hub_set and i not in open_hub_set) or (j in hub_set and j not in open_hub_set):
                closed_hub_violations += 1

    max_hub_cap_err = 0.0
    for h in inst.hub_nodes:
        z_open = 1.0 if h in open_hub_set else 0.0
        max_hub_cap_err = max(max_hub_cap_err, max(0.0, hub_daily_used[h] - inst.hub_daily_cap[h] * z_open))
        for tau in range(t_cyc):
            max_hub_cap_err = max(
                max_hub_cap_err,
                max(0.0, hub_slot_used[(h, tau)] - inst.hub_slot_cap[h] * z_open),
            )

    # 5. Verify exact integrality of y, e, g, M_v (proves Hoffman-Kruskal TU of e & g empirically!)
    max_int_err = 0.0
    if "LP" not in sol.solver_name:
        for val in list(sol.loaded_trucks.values()) + list(sol.empty_trucks.values()) + list(sol.holding_trucks.values()) + list(sol.fleet_size.values()):
            max_int_err = max(max_int_err, abs(val - round(val)))

    passed = (
        max_comm_err <= tol
        and max_vol_err <= tol
        and max_wt_err <= tol
        and max_fleet_bal_err <= tol
        and max_fleet_size_err <= tol
        and max_hub_cap_err <= tol
        and max_int_err <= tol
        and closed_hub_violations == 0
        and hos_violations == 0
        and spot_cap_violations == 0
    )

    return AuditReport(
        passed=passed,
        max_comm_balance_err=max_comm_err,
        max_vol_cap_err=max_vol_err,
        max_wt_cap_err=max_wt_err,
        max_fleet_balance_err=max_fleet_bal_err,
        max_fleet_size_err=max_fleet_size_err,
        max_hub_cap_err=max_hub_cap_err,
        closed_hub_violations=closed_hub_violations,
        hos_violations=hos_violations,
        spot_cap_violations=spot_cap_violations,
        max_integrality_err=max_int_err,
    )


def compute_kpis(inst: SSNDInstance, sol: SSNDSolution) -> dict[str, Any]:
    """Compute the full set of mandatory Middle Mile KPIs + feasibility audit."""
    t_cyc = inst.t_cyc
    hub_set = set(inst.hub_nodes)

    total_demand_pallets = sum(c.demand_pallets for c in inst.commodities.values())
    total_demand_tons = sum(c.demand_tons for c in inst.commodities.values())
    total_late_pallets = sum(sol.late_pallets.values())
    total_unmet_pallets = sum(sol.unmet_pallets.values())
    delivered_pallets = max(0.0, total_demand_pallets - total_unmet_pallets)
    ontime_pallets = max(0.0, total_demand_pallets - total_late_pallets - total_unmet_pallets)

    # Ton-km: both O-D direct delivered ton-km and actual routed ton-km
    direct_od_ton_km = 0.0
    for cid, comm in inst.commodities.items():
        served_frac = max(0.0, (comm.demand_pallets - sol.unmet_pallets.get(cid, 0.0)) / comm.demand_pallets)
        direct_od_ton_km += comm.demand_tons * served_frac * comm.direct_dist_km

    routed_pallet_km = 0.0
    routed_ton_km = 0.0
    for (cid, i, j, _td, _ta), val in sol.cargo_flows.items():
        d_km = inst.physical_arcs[(i, j)].dist_km
        routed_pallet_km += val * d_km
        routed_ton_km += val * inst.commodities[cid].unit_weight_tons * d_km

    # Vehicle-km & capacity-km for Load Factor & Empty Miles
    loaded_veh_km = 0.0
    own_loaded_veh_km = 0.0
    empty_veh_km = 0.0
    cap_pallet_km = 0.0
    cap_ton_km = 0.0
    dispatches_by_veh: dict[str, float] = defaultdict(float)
    veh_km_by_type: dict[str, float] = defaultdict(float)

    for (v, i, j, _tau), cnt in sol.loaded_trucks.items():
        vspec = inst.vehicles[v]
        d_km = inst.physical_arcs[(i, j)].dist_km
        vkm = cnt * d_km
        loaded_veh_km += vkm
        if vspec.is_own_fleet:
            own_loaded_veh_km += vkm
        cap_pallet_km += cnt * vspec.cap_pallets * d_km
        cap_ton_km += cnt * vspec.cap_tons * d_km
        dispatches_by_veh[v] += cnt
        veh_km_by_type[v] += vkm

    for (v, i, j, _tau), cnt in sol.empty_trucks.items():
        d_km = inst.physical_arcs[(i, j)].dist_km
        empty_veh_km += cnt * d_km

    total_veh_km = loaded_veh_km + empty_veh_km
    load_factor_vol_pct = 100.0 * routed_pallet_km / max(1e-9, cap_pallet_km)
    load_factor_wt_pct = 100.0 * routed_ton_km / max(1e-9, cap_ton_km)
    empty_miles_total_pct = 100.0 * empty_veh_km / max(1e-9, total_veh_km)
    empty_miles_own_pct = 100.0 * empty_veh_km / max(1e-9, own_loaded_veh_km + empty_veh_km)

    # Hop decomposition (Direct Injection vs. 1-Hop vs. 2+-Hop)
    hops = decompose_commodity_hops(inst, sol)

    # Hub utilization details
    hub_daily_vol: dict[str, float] = defaultdict(float)
    hub_slot_vol: dict[tuple[str, int], float] = defaultdict(float)
    for (_cid, _i, j, _td, ta), val in sol.cargo_flows.items():
        if j in hub_set:
            hub_daily_vol[j] += val
            tau_dock = (ta - inst.hub_sort_slots[j]) % t_cyc
            hub_slot_vol[(j, tau_dock)] += val

    hub_metrics: dict[str, dict[str, Any]] = {}
    for h in inst.hub_nodes:
        is_open = h in sol.open_hubs
        daily_p = hub_daily_vol[h]
        peak_slot_p = max((hub_slot_vol[(h, tau)] for tau in range(t_cyc)), default=0.0)
        hub_metrics[h] = {
            "name": inst.nodes[h].short_name,
            "open": is_open,
            "daily_pallets": round(daily_p, 2),
            "daily_cap_pallets": inst.hub_daily_cap[h],
            "daily_util_pct": round(100.0 * daily_p / max(1e-9, inst.hub_daily_cap[h]), 2),
            "peak_slot_pallets": round(peak_slot_p, 2),
            "peak_slot_util_pct": round(100.0 * peak_slot_p / max(1e-9, inst.hub_slot_cap[h]), 2),
        }

    # Fleet mix % of loaded vehicle-km
    fleet_mix_pct = {
        v: round(100.0 * veh_km_by_type.get(v, 0.0) / max(1e-9, loaded_veh_km), 2)
        for v in inst.vehicles
    }

    audit = audit_solution(inst, sol)

    return {
        "instance_name": inst.name,
        "solver_name": sol.solver_name,
        "status": sol.status,
        "total_cost_usd": round(sol.objective_value, 2),
        "lower_bound_usd": sol.lower_bound,
        "mip_gap_pct": sol.mip_gap_pct,
        "solve_time_sec": sol.solve_time_sec,
        "cost_per_pallet_usd": round(sol.objective_value / max(1e-9, delivered_pallets), 2),
        "cost_per_od_ton_km_usd": round(sol.objective_value / max(1e-9, direct_od_ton_km), 4),
        "cost_per_routed_ton_km_usd": round(sol.objective_value / max(1e-9, routed_ton_km), 4),
        "load_factor_vol_pct": round(load_factor_vol_pct, 2),
        "load_factor_wt_pct": round(load_factor_wt_pct, 2),
        "direct_injection_pct": hops["direct_injection_pct"],
        "one_hop_pct": hops["one_hop_pct"],
        "two_plus_hop_pct": hops["two_plus_hop_pct"],
        "total_multihop_pct": hops["total_multihop_pct"],
        "empty_miles_total_pct": round(empty_miles_total_pct, 2),
        "empty_miles_own_fleet_pct": round(empty_miles_own_pct, 2),
        "loaded_veh_km": round(loaded_veh_km, 1),
        "empty_veh_km": round(empty_veh_km, 1),
        "total_veh_km": round(total_veh_km, 1),
        "otd_cpt_pct": round(100.0 * ontime_pallets / max(1e-9, total_demand_pallets), 2),
        "late_pct": round(100.0 * total_late_pallets / max(1e-9, total_demand_pallets), 2),
        "unmet_pct": round(100.0 * total_unmet_pallets / max(1e-9, total_demand_pallets), 2),
        "total_demand_pallets": round(total_demand_pallets, 2),
        "total_demand_tons": round(total_demand_tons, 2),
        "delivered_pallets": round(delivered_pallets, 2),
        "open_hubs": sol.open_hubs,
        "open_hub_count": len(sol.open_hubs),
        "hub_metrics": hub_metrics,
        "fleet_size": sol.fleet_size,
        "fleet_mix_loaded_vkm_pct": fleet_mix_pct,
        "loaded_dispatches_by_veh": {v: round(dispatches_by_veh.get(v, 0.0), 1) for v in inst.vehicles},
        "total_loaded_dispatches": round(sum(dispatches_by_veh.values()), 1),
        "total_empty_dispatches": round(sum(sol.empty_trucks.values()), 1),
        "circuity_factor": round(routed_ton_km / max(1e-9, direct_od_ton_km), 4),
        "cost_breakdown": sol.cost_breakdown,
        "model_stats": sol.model_stats,
        "audit": audit.to_dict(),
    }
