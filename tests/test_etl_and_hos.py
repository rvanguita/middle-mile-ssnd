"""Automated tests for real-data ETL, ATRI 2025 cost calibration, and FMCSA HOS rules."""

from __future__ import annotations

import json
import math

import pandas as pd

from middle_mile_ssnd.etl.build_instance import build_core_20_instance, summarize_instance
from middle_mile_ssnd.etl.config import (
    ATRI_2025_CPM,
    ATRI_2025_NON_FUEL_CPM,
    ATRI_2025_TOTAL_CPM,
    ATRI_OWNERSHIP_CPM,
    ATRI_RUNNING_CPM,
    CORE_20_NODES,
    DATA_PROCESSED_DIR,
    EXTENDED_30_NODES,
    build_vehicle_catalog,
)
from middle_mile_ssnd.etl.fetch_osrm import compute_hos_arc_metrics


def test_atri_2025_exact_line_item_sum() -> None:
    """Verify ATRI 2025 line-items sum exactly to $2.336/mi and split cleanly without double counting."""
    assert math.isclose(sum(ATRI_2025_CPM.values()), 2.336, abs_tol=1e-6)
    assert math.isclose(ATRI_2025_TOTAL_CPM, 2.336, abs_tol=1e-6)
    assert math.isclose(ATRI_2025_NON_FUEL_CPM, 1.854, abs_tol=1e-6)
    assert math.isclose(ATRI_RUNNING_CPM + ATRI_OWNERSHIP_CPM, 2.336, abs_tol=1e-6)


def test_vehicle_catalog_shock_multipliers() -> None:
    """Verify +15% diesel & spot shock strictly increases running & spot rates as calibrated."""
    base_v = build_vehicle_catalog(1.0, 1.0)
    shock_v = build_vehicle_catalog(1.15, 1.15)
    assert shock_v["OWN_53_SOLO"].running_cost_per_km > base_v["OWN_53_SOLO"].running_cost_per_km
    assert shock_v["SPOT_53_ONEWAY"].running_cost_per_km == round(
        base_v["SPOT_53_ONEWAY"].running_cost_per_km * 1.15, 5
    )
    assert not base_v["SPOT_53_ONEWAY"].is_own_fleet
    assert base_v["OWN_53_TEAM"].is_team


def test_fmcsa_hos_rules_boundaries() -> None:
    """Verify FMCSA 49 CFR Part 395 boundaries: <=5.5h turn, >8h 30m break, >11h solo blocked."""
    # Short regional arc (~350 km, ~3.5h car -> ~4.13h truck drive): solo OK, no break, no 10h rest
    short = compute_hos_arc_metrics(dist_km=350.0, osrm_car_seconds=3.5 * 3600)
    assert short["solo_feasible"] is True
    assert short["solo_break_hours"] == 0.0
    assert short["solo_post_rest_hours"] == 0.0

    # Medium-long arc (~920 km, ~8.0h car -> ~9.44h truck drive): solo OK, 0.5h break, 10h mandatory rest
    med = compute_hos_arc_metrics(dist_km=920.0, osrm_car_seconds=8.0 * 3600)
    assert med["solo_feasible"] is True
    assert med["solo_break_hours"] == 0.5
    assert med["solo_post_rest_hours"] == 10.0

    # Long haul (>11h truck drive, e.g., Chicago -> Boston ~1580 km): solo BLOCKED, team OK
    long_haul = compute_hos_arc_metrics(dist_km=1580.0, osrm_car_seconds=14.2 * 3600)
    assert long_haul["solo_feasible"] is False
    assert long_haul["team_feasible"] is True
    assert long_haul["team_post_rest_hours"] == 4.0


def test_real_faf5_and_osrm_artifacts_integrity() -> None:
    """Verify cached real FAF5.7.1 & OSRM processed files exist and match all 20/30 node codes."""
    faf20 = DATA_PROCESSED_DIR / "faf5_corridor_flows_20.csv"
    osrm20 = DATA_PROCESSED_DIR / "osrm_matrix_20.json"
    verified20 = DATA_PROCESSED_DIR / "faf5_zones_verified_20.json"

    assert faf20.exists() and osrm20.exists() and verified20.exists()

    df = pd.read_csv(faf20)
    assert len(df) > 100
    assert (df["tons_2024_kshort"] > 0).all()

    meta = json.loads(verified20.read_text(encoding="utf-8"))
    assert len(meta) == len(CORE_20_NODES) == 20

    osrm = json.loads(osrm20.read_text(encoding="utf-8"))
    assert len(osrm["arcs"]) == 20 * 19

    # Also verify 30-node files for scalability benchmark
    assert (DATA_PROCESSED_DIR / "faf5_corridor_flows_30.csv").exists()
    assert (DATA_PROCESSED_DIR / "osrm_matrix_30.json").exists()
    assert len(EXTENDED_30_NODES) == 30


def test_core_20_instance_assembly_and_pruning() -> None:
    """Verify SSNDInstance builds cleanly with positive demand and effective exact reachability pruning."""
    inst = build_core_20_instance()
    summary = summarize_instance(inst)
    assert summary["node_count"] == 20
    assert summary["commodity_count"] >= 40
    assert summary["total_demand_pallets"] > 500
    assert summary["pruning_reduction_pct"] > 50.0
    assert summary["solo_hos_blocked_cargo_arcs"] > 0
