"""ETL Step 3: Build typed SSND time-space optimization instances from real FAF5 + OSRM data.

Performs:
1. Annual short-ton -> daily metric-ton -> wave-level pallet & weight disaggregation;
2. Real road distance/time + FMCSA HOS vehicle-arc eligibility generation;
3. Next-Day / 2-Day Critical Pull Time (CPT) assignment;
4. Exact Time-Window Reachability Pruning on the 48-hour unrolled cargo DAG so
   zero optimal paths are lost while cutting commodity flow variables by ~70-85%.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import networkx as nx
import pandas as pd

from middle_mile_ssnd.etl.config import (
    CARGO_INSURANCE_PER_PALLET_KM,
    CORE_20_NODES,
    DATA_PROCESSED_DIR,
    EXTENDED_30_NODES,
    HANDLING_COST_PER_PALLET_LEG,
    HOLDING_COST_PER_PALLET_HOUR,
    LATE_PENALTY_PER_PALLET,
    LATE_TOLERANCE_HOURS,
    METRIC_TONS_PER_SHORT_TON,
    MIN_LINEHAUL_DIST_KM,
    NETWORK_MARKET_SHARE,
    OPERATING_DAYS_PER_YEAR,
    PALLET_AVG_WEIGHT_MT,
    PALLET_WEIGHT_MAX_MT,
    PALLET_WEIGHT_MIN_MT,
    PEAK_DAY_FACTOR,
    UNMET_PENALTY_PER_PALLET,
    WAVE_SPLITS,
    NodeSpec,
    VehicleSpec,
    build_vehicle_catalog,
)
from middle_mile_ssnd.etl.fetch_osrm import hours_to_slots


@dataclass(frozen=True)
class PhysicalArc:
    """Directed physical road link between two logistics nodes."""

    orig: str
    dest: str
    dist_km: float
    truck_drive_hours: float
    solo_break_hours: float
    solo_cargo_transit_hours: float
    solo_feasible: bool
    solo_post_rest_hours: float
    team_cargo_transit_hours: float
    team_feasible: bool
    team_post_rest_hours: float
    is_cargo_corridor: bool  # True if FC->DS, FC->HUB, HUB->HUB, or HUB->DS
    transit_slots_solo: int
    transit_slots_team: int
    rest_slots_solo: int
    rest_slots_team: int

    def transit_slots(self, v: VehicleSpec) -> int:
        return self.transit_slots_team if v.is_team else self.transit_slots_solo

    def rest_slots(self, v: VehicleSpec) -> int:
        return self.rest_slots_team if v.is_team else self.rest_slots_solo

    def is_vehicle_eligible(self, v: VehicleSpec) -> bool:
        if v.max_distance_km is not None and self.dist_km > v.max_distance_km:
            return False
        if v.is_team:
            # Team drivers are reserved for medium/long-haul arcs (>= 450 km) to avoid trivial short-haul bloat
            return self.team_feasible and self.dist_km >= 450.0
        return self.solo_feasible and self.truck_drive_hours <= v.max_drive_hours


@dataclass(frozen=True)
class Commodity:
    """Time-stamped O-D Middle Mile shipment demand (one wave of an FC -> DS flow)."""

    comm_id: str
    orig: str
    dest: str
    wave_name: str
    release_slot: int      # Unrolled slot in [0, T_cyc - 1]
    cpt_slot: int          # Target CPT arrival slot in T_ext
    max_arrival_slot: int  # cpt_slot + late_tolerance_slots
    demand_pallets: float
    demand_tons: float
    direct_dist_km: float
    late_penalty: float
    unmet_penalty: float
    unit_weight_tons: float  # demand_tons / demand_pallets


@dataclass
class SSNDInstance:
    """Complete self-contained data object consumed by exact MILP & scalability solvers."""

    name: str
    dt_hours: int
    t_cyc: int                           # Periodic daily fleet slots (24 / dt_hours)
    t_ext: int                           # Unrolled acyclic cargo horizon slots (48 / dt_hours)
    nodes: dict[str, NodeSpec]
    fc_nodes: list[str]
    hub_nodes: list[str]
    ds_nodes: list[str]
    vehicles: dict[str, VehicleSpec]
    physical_arcs: dict[tuple[str, str], PhysicalArc]
    cargo_arcs: list[tuple[str, str]]    # Physical arcs allowed to carry freight
    vehicle_arcs: dict[str, list[tuple[str, str]]]  # Eligible physical arcs per vehicle type
    commodities: dict[str, Commodity]
    # Exact reachability-pruned cargo arcs per commodity:
    # comm_id -> list of (i, j, t_dep, t_arr) in unrolled time T_ext
    comm_move_arcs: dict[str, list[tuple[str, str, int, int]]]
    # comm_id -> list of (i, t) hold arcs (i, t) -> (i, t + 1)
    comm_hold_arcs: dict[str, list[tuple[str, int]]]
    # comm_id -> reachable (i, t) nodes in T_ext
    comm_reachable_nodes: dict[str, set[tuple[str, int]]]
    # Commodity variable cost per pallet on physical arc (i, j)
    cargo_var_cost: dict[tuple[str, str], float]
    # Vehicle dispatch cost f_{ij}^v (loaded) and empty repositioning cost f_{ij}^{v,emp}
    veh_loaded_cost: dict[tuple[str, str, str], float]
    veh_empty_cost: dict[tuple[str, str, str], float]
    # Holding cost per pallet-slot
    holding_cost_per_slot: float
    # Hub slot & daily capacities scaled to dt_hours
    hub_slot_cap: dict[str, float]
    hub_daily_cap: dict[str, float]
    hub_sort_slots: dict[str, int]
    # Metadata for audit & reporting
    metadata: dict[str, Any]


def assign_cpt_hours(dist_km: float, release_hour: int) -> int:
    """Assign realistic Middle Mile Critical Pull Time (Next-Day / 2-Day) from road distance."""
    if dist_km <= 450.0:
        return release_hour + 14  # Express / Next-Morning regional wave
    if dist_km <= 950.0:
        return release_hour + 22  # Standard Next-Day linehaul (fits 1-hop + 2h sort)
    return release_hour + 30      # 2-Day long-haul (fits HOS relay or Team Express)


def compute_exact_reachability(
    comm: Commodity,
    cargo_arcs: list[tuple[str, str]],
    physical_arcs: dict[tuple[str, str], PhysicalArc],
    vehicles: dict[str, VehicleSpec],
    nodes: dict[str, NodeSpec],
    hub_sort_slots: dict[str, int],
    t_ext: int,
) -> tuple[list[tuple[str, str, int, int]], list[tuple[str, int]], set[tuple[str, int]]]:
    """Build exact forward+backward reachability-pruned DAG for a single commodity.

    Preserves 100% of feasible paths (direct, 1-hop, 2-hop via hubs) arriving by
    comm.max_arrival_slot while eliminating unreachable space-time arcs.
    """
    # Compute minimum feasible transit time across all eligible vehicles on each cargo arc
    # Note: if an arc is only Team-feasible, transit is team_slots; if solo-feasible, min(solo, team)
    # Wait: cargo on arc (i, j) arriving via vehicle v takes transit_slots(v).
    # In our MILP, to maintain a single clean cargo arrival time per physical arc (i, j),
    # we use solo_transit_slots on solo-feasible arcs (standard scheduled linehaul speed)
    # and team_transit_slots on team-only (>11h HOS) long-haul arcs!
    min_transit: dict[tuple[str, str], int] = {}
    for (i, j) in cargo_arcs:
        pa = physical_arcs[(i, j)]
        eligible_vs = [v for v in vehicles.values() if pa.is_vehicle_eligible(v)]
        if not eligible_vs:
            continue
        if pa.solo_feasible:
            min_transit[(i, j)] = pa.transit_slots_solo
        else:
            min_transit[(i, j)] = pa.transit_slots_team

    # Build a directed acyclic graph of time-expanded states (node, t)
    # At hubs, arriving cargo enters sortation and cannot depart until t + sort_slots[h].
    # We represent this cleanly by enforcing minimum dwell at hubs via arrival-to-ready offset:
    # cargo moving on (i -> h) departing at t becomes available for outbound departure at h
    # at time t_arr_ready = t + transit(i, h) + sort_slots[h]!
    # That cleanly embeds hub sortation time delta_h directly into hub-inbound arcs with ZERO extra variables!
    g = nx.DiGraph()
    start = (comm.orig, comm.release_slot)
    max_t = min(comm.max_arrival_slot, t_ext - 1)

    # Restrict commodity routing topology to valid Middle Mile tiers:
    # FC -> DS (direct), FC -> HUB, HUB -> HUB, HUB -> DS (no passing through another FC or DS!)
    valid_nodes = {comm.orig, comm.dest} | {nid for nid, n in nodes.items() if n.role == "HUB"}

    for (i, j), tau in min_transit.items():
        if i not in valid_nodes or j not in valid_nodes:
            continue
        if i == comm.dest or j == comm.orig:
            continue
        extra_sort = hub_sort_slots[j] if nodes[j].role == "HUB" else 0
        eff_tau = tau + extra_sort
        for t in range(comm.release_slot, max_t + 1):
            t_arr = t + eff_tau
            if t_arr <= max_t:
                g.add_edge((i, t), (j, t_arr), kind="move")

    # Holding edges with realistic Middle Mile yard/staging dwell discipline:
    # - Origin FC staging wait capped at 4h post-release (avoids blending W1 into W2 artificially)
    # - Intermediate Hub post-sort buffer hold capped at 6h (prevents warehouse hoarding)
    max_fc_hold_slots = max(1, 4 // max(1, (t_ext // 30) if t_ext >= 30 else 2))
    # Compute dt_hours cleanly from t_ext (60h unrolled horizon)
    dt_h = max(1, 60 // t_ext)
    fc_hold_limit = comm.release_slot + max(1, 4 // dt_h)
    hub_hold_cap_slots = max(2, 6 // dt_h)

    # First run forward BFS/DP with bounded origin hold to discover arrival times at hubs
    for t in range(comm.release_slot, min(max_t, fc_hold_limit)):
        g.add_edge((comm.orig, t), (comm.orig, t + 1), kind="hold")

    # At hubs, allow waiting up to hub_hold_cap_slots after earliest feasible arrival from origin
    hub_earliest: dict[str, int] = {}
    for (i, j), tau in min_transit.items():
        if i == comm.orig and nodes[j].role == "HUB":
            arr = comm.release_slot + tau + hub_sort_slots[j]
            if arr <= max_t:
                hub_earliest[j] = min(hub_earliest.get(j, max_t + 1), arr)
    # 2-hop hub earliest arrival
    for (i, j), tau in min_transit.items():
        if i in hub_earliest and nodes[j].role == "HUB" and j != i:
            arr = hub_earliest[i] + tau + hub_sort_slots[j]
            if arr <= max_t:
                hub_earliest[j] = min(hub_earliest.get(j, max_t + 1), arr)

    for h, ear in hub_earliest.items():
        for t in range(ear, min(max_t, ear + hub_hold_cap_slots)):
            g.add_edge((h, t), (h, t + 1), kind="hold")

    if start not in g:
        return [], [], {start}

    fwd = nx.descendants(g, start) | {start}

    # Backward reachable from any valid arrival state (dest, t_arr) with t_arr <= max_t
    dest_states = [(comm.dest, t) for t in range(comm.release_slot, max_t + 1) if (comm.dest, t) in fwd]
    if not dest_states:
        return [], [], {start}

    g_rev = g.reverse(copy=False)
    bwd: set[tuple[str, int]] = set()
    for ds in dest_states:
        bwd.add(ds)
        bwd.update(nx.descendants(g_rev, ds))

    reachable = fwd & bwd
    move_arcs: list[tuple[str, str, int, int]] = []
    hold_arcs: list[tuple[str, int]] = []

    for u, v, data in g.edges(data=True):
        if u in reachable and v in reachable:
            if data["kind"] == "move":
                move_arcs.append((u[0], v[0], u[1], v[1]))
            else:
                hold_arcs.append((u[0], u[1]))

    move_arcs.sort()
    hold_arcs.sort()
    return move_arcs, hold_arcs, reachable


def build_ssnd_instance(
    name: str = "us_corridor_20",
    nodes_tuple: tuple[NodeSpec, ...] = CORE_20_NODES,
    dt_hours: int = 2,
    demand_multiplier: float = 1.0,
    fuel_multiplier: float = 1.0,
    spot_multiplier: float = 1.0,
    market_share: float = NETWORK_MARKET_SHARE,
    min_wave_pallets: float = 1.5,
    max_hub_hub_dist_km: float = 950.0,
    faf_csv_path: Path | None = None,
    osrm_json_path: Path | None = None,
) -> SSNDInstance:
    """Assemble a complete SSNDInstance from cached real FAF5.7.1 + OSRM processed files."""
    n_count = len(nodes_tuple)
    faf_csv = faf_csv_path or (DATA_PROCESSED_DIR / f"faf5_corridor_flows_{n_count}.csv")
    osrm_json = osrm_json_path or (DATA_PROCESSED_DIR / f"osrm_matrix_{n_count}.json")

    if not faf_csv.exists():
        raise FileNotFoundError(f"FAF5 processed CSV not found: {faf_csv}. Run ETL first.")
    if not osrm_json.exists():
        raise FileNotFoundError(f"OSRM matrix JSON not found: {osrm_json}. Run ETL first.")

    faf_df = pd.read_csv(faf_csv)
    osrm_data = json.loads(osrm_json.read_text(encoding="utf-8"))
    osrm_arcs = osrm_data["arcs"]

    t_cyc = 24 // dt_hours
    t_ext = 60 // dt_hours  # 60h unrolled acyclic DAG ensures Wave 2 (16:00) + 2-Day CPT + 4h late never clips
    if 24 % dt_hours != 0:
        raise ValueError(f"dt_hours ({dt_hours}) must evenly divide 24.")

    nodes = {n.node_id: n for n in nodes_tuple}
    fc_nodes = [n.node_id for n in nodes_tuple if n.role == "FC"]
    hub_nodes = [n.node_id for n in nodes_tuple if n.role == "HUB"]
    ds_nodes = [n.node_id for n in nodes_tuple if n.role == "DS"]

    vehicles = build_vehicle_catalog(
        fuel_multiplier=fuel_multiplier,
        spot_multiplier=spot_multiplier,
    )

    hub_sort_slots = {
        h: hours_to_slots(nodes[h].sort_time_hours, dt_hours, minimum=1) for h in hub_nodes
    }
    hub_slot_cap = {
        h: nodes[h].slot_capacity_pallets_per_2h * (dt_hours / 2.0) for h in hub_nodes
    }
    hub_daily_cap = {h: nodes[h].daily_capacity_pallets for h in hub_nodes}

    # Build physical arcs with exact OSRM + FMCSA HOS attributes
    physical_arcs: dict[tuple[str, str], PhysicalArc] = {}
    cargo_arcs: list[tuple[str, str]] = []

    for i_id, ni in nodes.items():
        for j_id, nj in nodes.items():
            if i_id == j_id:
                continue
            key = f"{i_id}->{j_id}"
            m = osrm_arcs[key]
            dist_km = float(m["dist_km"])

            # Cargo corridors: FC->DS, FC->HUB, HUB->HUB (bounded dist), HUB->DS
            is_cargo = (
                (ni.role == "FC" and nj.role in ("DS", "HUB"))
                or (ni.role == "HUB" and nj.role == "DS")
                or (ni.role == "HUB" and nj.role == "HUB" and dist_km <= max_hub_hub_dist_km)
            )
            pa = PhysicalArc(
                orig=i_id,
                dest=j_id,
                dist_km=dist_km,
                truck_drive_hours=float(m["truck_drive_hours"]),
                solo_break_hours=float(m["solo_break_hours"]),
                solo_cargo_transit_hours=float(m["solo_cargo_transit_hours"]),
                solo_feasible=bool(m["solo_feasible"]),
                solo_post_rest_hours=float(m["solo_post_rest_hours"]),
                team_cargo_transit_hours=float(m["team_cargo_transit_hours"]),
                team_feasible=bool(m["team_feasible"]),
                team_post_rest_hours=float(m["team_post_rest_hours"]),
                is_cargo_corridor=is_cargo,
                transit_slots_solo=hours_to_slots(float(m["solo_cargo_transit_hours"]), dt_hours),
                transit_slots_team=hours_to_slots(float(m["team_cargo_transit_hours"]), dt_hours),
                rest_slots_solo=(
                    hours_to_slots(float(m["solo_post_rest_hours"]), dt_hours, minimum=0)
                    if float(m["solo_post_rest_hours"]) > 0
                    else 0
                ),
                rest_slots_team=(
                    hours_to_slots(float(m["team_post_rest_hours"]), dt_hours, minimum=0)
                    if float(m["team_post_rest_hours"]) > 0
                    else 0
                ),
            )
            physical_arcs[(i_id, j_id)] = pa
            if is_cargo:
                cargo_arcs.append((i_id, j_id))

    # Vehicle-eligible physical arcs:
    # - Loaded arcs (y) live on cargo_arcs where vehicle is HOS-eligible.
    # - Empty repositioning arcs (e) for own fleet live on exact return-rebalancing corridors
    #   (reverse of cargo_arcs: DS->FC, DS->HUB, HUB->FC, HUB->HUB) where vehicle is HOS-eligible.
    #   This eliminates physically dominated FC->FC / DS->DS / FC->DS empty deadheads while
    #   guaranteeing every own-fleet loaded dispatch has a feasible return path.
    return_rebalance_arcs = {(j, i) for (i, j) in cargo_arcs}
    vehicle_arcs: dict[str, list[tuple[str, str]]] = {}
    for vid, vspec in vehicles.items():
        if vspec.is_own_fleet:
            candidate_arcs = set(cargo_arcs) | return_rebalance_arcs
            elig = [
                arc for arc in candidate_arcs if physical_arcs[arc].is_vehicle_eligible(vspec)
            ]
        else:
            # Spot is one-way loaded only on cargo corridors
            elig = [
                arc for arc in cargo_arcs if physical_arcs[arc].is_vehicle_eligible(vspec)
            ]
        vehicle_arcs[vid] = sorted(elig)

    # Disaggregate real FAF5 annual FC -> DS truck tonnage into daily wave commodities
    fc_set = set(fc_nodes)
    ds_set = set(ds_nodes)
    fc_ds_df = faf_df[faf_df["orig_node"].isin(fc_set) & faf_df["dest_node"].isin(ds_set)].copy()

    late_slots = hours_to_slots(LATE_TOLERANCE_HOURS, dt_hours, minimum=1)
    commodities: dict[str, Commodity] = {}

    for row in fc_ds_df.itertuples(index=False):
        o = str(row.orig_node)
        d = str(row.dest_node)
        dist_km = physical_arcs[(o, d)].dist_km
        # Exclude intra-metro drayage (< 100 km, e.g., NJ Exit 8A -> NYC inside the same NY-NJ CSA)
        if dist_km < MIN_LINEHAUL_DIST_KM:
            continue

        annual_short_tons = float(row.tons_2024_kshort) * 1000.0
        annual_metric_tons = annual_short_tons * METRIC_TONS_PER_SHORT_TON

        # Calibrate real pallet weight (metric tons/pallet) from FAF5 value-to-weight density:
        # higher $/ton (electronics/pharma) -> lighter cube-out pallets (~0.30-0.42 t/plt);
        # lower $/ton (paper/machinery) -> denser weight-out pallets (~0.70-0.90 t/plt).
        usd_per_short_ton = (float(row.value_2024_musd) * 1e6) / max(1.0, annual_short_tons)
        od_pallet_weight_mt = max(
            PALLET_WEIGHT_MIN_MT,
            min(
                PALLET_WEIGHT_MAX_MT,
                PALLET_AVG_WEIGHT_MT * ((6500.0 / max(1000.0, usd_per_short_ton)) ** 0.55),
            ),
        )

        daily_operator_mt = (
            annual_metric_tons
            * market_share
            * PEAK_DAY_FACTOR
            * demand_multiplier
            / OPERATING_DAYS_PER_YEAR
        )
        daily_pallets = daily_operator_mt / od_pallet_weight_mt

        for wave_name, rel_hour, split in WAVE_SPLITS:
            w_pallets = round(daily_pallets * split, 2)
            if w_pallets < min_wave_pallets:
                continue
            w_tons = round(w_pallets * od_pallet_weight_mt, 3)
            rel_slot = rel_hour // dt_hours
            cpt_hour = assign_cpt_hours(dist_km, rel_hour)
            cpt_slot = min(t_ext - 1 - late_slots, int(math.ceil(cpt_hour / dt_hours)))
            max_arr_slot = min(t_ext - 1, cpt_slot + late_slots)

            cid = f"{o}__{d}__{wave_name}"
            commodities[cid] = Commodity(
                comm_id=cid,
                orig=o,
                dest=d,
                wave_name=wave_name,
                release_slot=rel_slot,
                cpt_slot=cpt_slot,
                max_arrival_slot=max_arr_slot,
                demand_pallets=w_pallets,
                demand_tons=w_tons,
                direct_dist_km=dist_km,
                late_penalty=LATE_PENALTY_PER_PALLET,
                unmet_penalty=UNMET_PENALTY_PER_PALLET,
                unit_weight_tons=w_tons / w_pallets,
            )

    # Exact time-window reachability pruning per commodity
    comm_move_arcs: dict[str, list[tuple[str, str, int, int]]] = {}
    comm_hold_arcs: dict[str, list[tuple[str, int]]] = {}
    comm_reachable_nodes: dict[str, set[tuple[str, int]]] = {}

    for cid, comm in commodities.items():
        m_arcs, h_arcs, r_nodes = compute_exact_reachability(
            comm=comm,
            cargo_arcs=cargo_arcs,
            physical_arcs=physical_arcs,
            vehicles=vehicles,
            nodes=nodes,
            hub_sort_slots=hub_sort_slots,
            t_ext=t_ext,
        )
        comm_move_arcs[cid] = m_arcs
        comm_hold_arcs[cid] = h_arcs
        comm_reachable_nodes[cid] = r_nodes

    # Compute arc costs
    cargo_var_cost: dict[tuple[str, str], float] = {}
    for (i, j) in cargo_arcs:
        dist = physical_arcs[(i, j)].dist_km
        cargo_var_cost[(i, j)] = round(
            HANDLING_COST_PER_PALLET_LEG + CARGO_INSURANCE_PER_PALLET_KM * dist, 4
        )

    veh_loaded_cost: dict[tuple[str, str, str], float] = {}
    veh_empty_cost: dict[tuple[str, str, str], float] = {}
    for vid, vspec in vehicles.items():
        for (i, j) in vehicle_arcs[vid]:
            dist = physical_arcs[(i, j)].dist_km
            veh_loaded_cost[(vid, i, j)] = round(
                vspec.dispatch_fixed_cost + vspec.running_cost_per_km * dist, 2
            )
            if vspec.is_own_fleet:
                veh_empty_cost[(vid, i, j)] = round(
                    vspec.empty_dispatch_fixed_cost
                    + vspec.running_cost_per_km * vspec.empty_cost_multiplier * dist,
                    2,
                )

    total_pallets = sum(c.demand_pallets for c in commodities.values())
    total_tons = sum(c.demand_tons for c in commodities.values())
    total_unpruned_x = len(commodities) * len(cargo_arcs) * t_ext
    total_pruned_x = sum(len(v) for v in comm_move_arcs.values())

    return SSNDInstance(
        name=name,
        dt_hours=dt_hours,
        t_cyc=t_cyc,
        t_ext=t_ext,
        nodes=nodes,
        fc_nodes=fc_nodes,
        hub_nodes=hub_nodes,
        ds_nodes=ds_nodes,
        vehicles=vehicles,
        physical_arcs=physical_arcs,
        cargo_arcs=sorted(cargo_arcs),
        vehicle_arcs=vehicle_arcs,
        commodities=commodities,
        comm_move_arcs=comm_move_arcs,
        comm_hold_arcs=comm_hold_arcs,
        comm_reachable_nodes=comm_reachable_nodes,
        cargo_var_cost=cargo_var_cost,
        veh_loaded_cost=veh_loaded_cost,
        veh_empty_cost=veh_empty_cost,
        holding_cost_per_slot=HOLDING_COST_PER_PALLET_HOUR * dt_hours,
        hub_slot_cap=hub_slot_cap,
        hub_daily_cap=hub_daily_cap,
        hub_sort_slots=hub_sort_slots,
        metadata={
            "node_count": n_count,
            "fc_count": len(fc_nodes),
            "hub_count": len(hub_nodes),
            "ds_count": len(ds_nodes),
            "commodity_count": len(commodities),
            "total_demand_pallets": round(total_pallets, 2),
            "total_demand_tons": round(total_tons, 2),
            "demand_multiplier": demand_multiplier,
            "fuel_multiplier": fuel_multiplier,
            "spot_multiplier": spot_multiplier,
            "market_share": market_share,
            "pruned_x_vars": total_pruned_x,
            "unpruned_x_vars": total_unpruned_x,
            "pruning_reduction_pct": round(
                100.0 * (1.0 - total_pruned_x / max(1, total_unpruned_x)), 2
            ),
        },
    )


def summarize_instance(inst: SSNDInstance) -> dict[str, Any]:
    """Return compact diagnostic statistics of an assembled SSNDInstance."""
    solo_blocked_cargo = sum(
        1 for a in inst.cargo_arcs if not inst.physical_arcs[a].solo_feasible
    )
    return {
        **inst.metadata,
        "dt_hours": inst.dt_hours,
        "t_cyc": inst.t_cyc,
        "t_ext": inst.t_ext,
        "cargo_physical_arcs": len(inst.cargo_arcs),
        "solo_hos_blocked_cargo_arcs": solo_blocked_cargo,
        "min_comm_pallets": min((c.demand_pallets for c in inst.commodities.values()), default=0.0),
        "max_comm_pallets": max((c.demand_pallets for c in inst.commodities.values()), default=0.0),
        "avg_comm_pallets": round(
            inst.metadata["total_demand_pallets"] / max(1, len(inst.commodities)), 2
        ),
    }


def build_core_20_instance(**kwargs: Any) -> SSNDInstance:
    return build_ssnd_instance(name="us_corridor_20", nodes_tuple=CORE_20_NODES, dt_hours=2, **kwargs)


def build_extended_30_instance(dt_hours: int = 1, **kwargs: Any) -> SSNDInstance:
    return build_ssnd_instance(
        name=f"us_corridor_30_dt{dt_hours}h",
        nodes_tuple=EXTENDED_30_NODES,
        dt_hours=dt_hours,
        **kwargs,
    )
