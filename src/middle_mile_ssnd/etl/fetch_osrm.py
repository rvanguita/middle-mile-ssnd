"""ETL Step 2: Fetch real asymmetric US road distance & duration matrix via OSRM.

Queries the public OpenStreetMap OSRM table service for the selected logistics parks,
calibrates passenger-car durations to Class 8 heavy-duty truck speeds, and evaluates
FMCSA Hours of Service (HOS) arc feasibility and mandatory rest parameters.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import requests

from middle_mile_ssnd.etl.config import (
    CORE_20_NODES,
    DATA_PROCESSED_DIR,
    EXTENDED_30_NODES,
    HOS_BREAK_DURATION_H,
    HOS_BREAK_TRIGGER_H,
    HOS_MANDATORY_REST_H,
    HOS_MAX_DRIVE_SOLO_H,
    HOS_MAX_DRIVE_TEAM_H,
    HOS_MAX_DUTY_WINDOW_H,
    HOS_ROUNDTRIP_REST_THRESHOLD_H,
    HOS_TEAM_TURNAROUND_H,
    OSRM_TABLE_URL,
    OSRM_TRUCK_TIME_FACTOR,
    TOTAL_DOCK_TIME_H,
    TRUCK_MAX_SPEED_KMH,
    NodeSpec,
)


def compute_hos_arc_metrics(dist_km: float, osrm_car_seconds: float) -> dict[str, Any]:
    """Apply Class 8 truck calibration and FMCSA HOS (49 CFR Part 395) rules to an arc."""
    car_hours = osrm_car_seconds / 3600.0
    # Class 8 heavy truck speed calibration with 100 km/h (~62 mph) governor cap
    drive_hours = max(car_hours * OSRM_TRUCK_TIME_FACTOR, dist_km / TRUCK_MAX_SPEED_KMH)

    # Mandatory 30-minute break after 8 cumulative driving hours (solo)
    solo_break_h = HOS_BREAK_DURATION_H if drive_hours > HOS_BREAK_TRIGGER_H else 0.0
    solo_duty_h = drive_hours + solo_break_h + TOTAL_DOCK_TIME_H
    solo_feasible = (drive_hours <= HOS_MAX_DRIVE_SOLO_H) and (solo_duty_h <= HOS_MAX_DUTY_WINDOW_H)

    # Mandatory 10h off-duty rest if arc exceeds single-shift roundtrip threshold (>5.5h driving)
    solo_rest_h = HOS_MANDATORY_REST_H if drive_hours > HOS_ROUNDTRIP_REST_THRESHOLD_H else 0.0

    # Team driver (two alternating drivers in sleeper berth)
    team_duty_h = drive_hours + TOTAL_DOCK_TIME_H
    team_feasible = drive_hours <= HOS_MAX_DRIVE_TEAM_H
    team_rest_h = HOS_TEAM_TURNAROUND_H if drive_hours > HOS_MAX_DRIVE_SOLO_H else 0.0

    return {
        "dist_km": round(dist_km, 2),
        "osrm_car_hours": round(car_hours, 3),
        "truck_drive_hours": round(drive_hours, 3),
        "solo_break_hours": solo_break_h,
        "solo_cargo_transit_hours": round(solo_duty_h, 3),
        "solo_feasible": solo_feasible,
        "solo_post_rest_hours": solo_rest_h,
        "team_cargo_transit_hours": round(team_duty_h, 3),
        "team_feasible": team_feasible,
        "team_post_rest_hours": team_rest_h,
    }


def fetch_osrm_matrix(
    nodes: tuple[NodeSpec, ...] = CORE_20_NODES,
    output_json: Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Fetch full N x N asymmetric road distance & time matrix from OSRM."""
    DATA_PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    out_path = output_json or (DATA_PROCESSED_DIR / f"osrm_matrix_{len(nodes)}.json")
    if out_path.exists() and not force:
        print(f"[OSRM] Using cached road matrix: {out_path}")
        return json.loads(out_path.read_text(encoding="utf-8"))

    coords_str = ";".join(f"{n.lon:.5f},{n.lat:.5f}" for n in nodes)
    url = f"{OSRM_TABLE_URL}/{coords_str}"
    params = {"annotations": "duration,distance"}
    print(f"[OSRM] Querying public OSRM table API for {len(nodes)} US logistics nodes...")
    resp = requests.get(url, params=params, timeout=60)
    resp.raise_for_status()
    raw = resp.json()
    if raw.get("code") != "Ok":
        raise RuntimeError(f"OSRM table request failed: {raw}")

    distances = raw["distances"]  # meters
    durations = raw["durations"]  # seconds

    arcs: dict[str, dict[str, Any]] = {}
    for i, ni in enumerate(nodes):
        for j, nj in enumerate(nodes):
            if i == j:
                continue
            d_m = distances[i][j]
            t_s = durations[i][j]
            if d_m is None or t_s is None or d_m <= 0:
                raise RuntimeError(f"OSRM returned invalid distance/duration for {ni.node_id}->{nj.node_id}")
            key = f"{ni.node_id}->{nj.node_id}"
            arcs[key] = compute_hos_arc_metrics(dist_km=d_m / 1000.0, osrm_car_seconds=t_s)

    payload = {
        "source": "OSRM Public Driving Table API (OpenStreetMap US Road Network)",
        "node_count": len(nodes),
        "nodes": [
            {
                "node_id": n.node_id,
                "faf_code": n.faf_code,
                "role": n.role,
                "lat": n.lat,
                "lon": n.lon,
            }
            for n in nodes
        ],
        "truck_calibration": {
            "osrm_truck_time_factor": OSRM_TRUCK_TIME_FACTOR,
            "max_truck_speed_kmh": TRUCK_MAX_SPEED_KMH,
            "dock_time_hours": TOTAL_DOCK_TIME_H,
            "hos_max_drive_solo_h": HOS_MAX_DRIVE_SOLO_H,
            "hos_max_duty_solo_h": HOS_MAX_DUTY_WINDOW_H,
            "hos_break_trigger_h": HOS_BREAK_TRIGGER_H,
            "hos_break_duration_h": HOS_BREAK_DURATION_H,
            "hos_mandatory_rest_h": HOS_MANDATORY_REST_H,
        },
        "arcs": arcs,
    }
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    solo_blocked = sum(1 for a in arcs.values() if not a["solo_feasible"])
    needs_break = sum(1 for a in arcs.values() if a["solo_feasible"] and a["solo_break_hours"] > 0)
    print(
        f"[OSRM] Saved {len(arcs)} directed road arcs to {out_path} "
        f"(HOS solo >11h blocked: {solo_blocked}, >8h 30-min break: {needs_break})"
    )
    return payload


def hours_to_slots(hours: float, dt_hours: int, minimum: int = 1) -> int:
    """Convert continuous hours into discrete time slots."""
    return max(minimum, int(math.ceil(hours / dt_hours)))


def run_osrm_etl(force: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fetch OSRM road matrices for both 20-node and 30-node networks."""
    m20 = fetch_osrm_matrix(CORE_20_NODES, force=force)
    m30 = fetch_osrm_matrix(EXTENDED_30_NODES, force=force)
    return m20, m30


if __name__ == "__main__":
    run_osrm_etl()
