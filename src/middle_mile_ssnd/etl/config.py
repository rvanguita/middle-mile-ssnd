"""Calibrated real-world configuration for US Middle Mile SSND optimization.

All geographic zones, cost benchmarks, and regulatory parameters are sourced from:
- BTS / ORNL Freight Analysis Framework Version 5.7.1 (2018-2024 Regional Database)
- ATRI "An Analysis of the Operational Costs of Trucking: 2026 Update" (2025 data: $2.336/mi)
- FMCSA Hours of Service (49 CFR Part 395, Property-Carrying Drivers)
- OpenStreetMap / OSRM public driving routing network
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

# ---------------------------------------------------------------------------
# Paths & Upstream Real Data Sources
# ---------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parents[3]
DATA_RAW_DIR = PROJECT_ROOT / "data" / "raw"
DATA_PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
OUTPUTS_DIR = PROJECT_ROOT / "outputs"
DOCS_DIR = PROJECT_ROOT / "docs"

FAF5_ZIP_URL = "https://faf.ornl.gov/faf5/Data/Download_Files/FAF5.7.1_2018-2024.zip"
FAF5_LOCAL_ZIP = DATA_RAW_DIR / "FAF5.7.1_2018-2024.zip"
OSRM_TABLE_URL = "https://router.project-osrm.org/table/v1/driving"

KM_PER_MILE = 1.609344
METRIC_TONS_PER_SHORT_TON = 0.90718474

# ---------------------------------------------------------------------------
# ATRI 2025 (2026 Update) — Exact Published Marginal Cost per Mile ($2.336/mi)
# ---------------------------------------------------------------------------
ATRI_2025_CPM: dict[str, float] = {
    "driver_wages": 0.818,
    "fuel": 0.482,
    "truck_trailer_payments": 0.404,
    "repair_maintenance": 0.215,
    "driver_benefits": 0.210,
    "insurance_premiums": 0.106,
    "tires": 0.050,
    "tolls": 0.043,
    "permits_licenses": 0.008,
}
ATRI_2025_TOTAL_CPM = round(sum(ATRI_2025_CPM.values()), 3)  # 2.336 USD/mi
ATRI_2025_NON_FUEL_CPM = round(ATRI_2025_TOTAL_CPM - ATRI_2025_CPM["fuel"], 3)  # 1.854 USD/mi

# Split into distance-running marginal costs vs. annualized fixed equipment ownership
# so fleet-sizing fixed daily cost M_v does not double-count equipment lease/insurance.
ATRI_RUNNING_CPM = (
    ATRI_2025_CPM["driver_wages"]
    + ATRI_2025_CPM["driver_benefits"]
    + ATRI_2025_CPM["fuel"]
    + ATRI_2025_CPM["repair_maintenance"]
    + ATRI_2025_CPM["tires"]
    + ATRI_2025_CPM["tolls"]
)  # 1.818 USD/mi -> 1.12965 USD/km

ATRI_OWNERSHIP_CPM = (
    ATRI_2025_CPM["truck_trailer_payments"]
    + ATRI_2025_CPM["insurance_premiums"]
    + ATRI_2025_CPM["permits_licenses"]
)  # 0.518 USD/mi -> at 320 mi/day = $165.76/day

ATRI_FUEL_PER_KM = ATRI_2025_CPM["fuel"] / KM_PER_MILE  # 0.29950 USD/km
ATRI_RUNNING_PER_KM = ATRI_RUNNING_CPM / KM_PER_MILE  # 1.12965 USD/km
ATRI_TOTAL_PER_KM = ATRI_2025_TOTAL_CPM / KM_PER_MILE  # 1.45152 USD/km
ATRI_DRIVER_PER_KM = (ATRI_2025_CPM["driver_wages"] + ATRI_2025_CPM["driver_benefits"]) / KM_PER_MILE

# ---------------------------------------------------------------------------
# FMCSA Hours of Service (49 CFR Part 395 — Property-Carrying Vehicles)
# ---------------------------------------------------------------------------
HOS_MAX_DRIVE_SOLO_H = 11.0
HOS_MAX_DUTY_WINDOW_H = 14.0
HOS_BREAK_TRIGGER_H = 8.0
HOS_BREAK_DURATION_H = 0.5
HOS_MANDATORY_REST_H = 10.0
HOS_ROUNDTRIP_REST_THRESHOLD_H = 5.5  # Legs >5.5h drive cannot turn-and-burn inside 11h/14h
HOS_MAX_DRIVE_TEAM_H = 22.0
HOS_TEAM_TURNAROUND_H = 4.0

# Class 8 heavy-duty truck calibration over OSRM passenger-car road speeds
OSRM_TRUCK_TIME_FACTOR = 1.18
TRUCK_MAX_SPEED_KMH = 100.0  # ~62 mph governed linehaul speed
DOCK_TIME_ORIGIN_H = 0.5     # Pre-trip + yard hook
DOCK_TIME_DEST_H = 0.5       # Yard drop + post-trip
TOTAL_DOCK_TIME_H = DOCK_TIME_ORIGIN_H + DOCK_TIME_DEST_H

# ---------------------------------------------------------------------------
# FAF5 SCTG Commodity Filter (Consolidatable Middle-Mile / Retail / E-Commerce)
# ---------------------------------------------------------------------------
# Excludes bulk commodities (gravel, coal, crude oil, logs, live animals, grains).
MIDDLE_MILE_SCTG_CODES: dict[int, str] = {
    21: "Pharmaceutical products",
    24: "Plastics and rubber",
    27: "Pulp, newsprint, paper, and paperboard",
    28: "Paper or paperboard articles",
    29: "Printed products",
    30: "Textiles, leather, and articles",
    34: "Machinery",
    35: "Electronic and other electrical equipment",
    38: "Precision instruments and apparatus",
    39: "Furniture, mattresses, lamps, lighting",
    40: "Miscellaneous manufactured products",
    43: "Mixed freight (consolidated retail/e-commerce/LTL)",
}

# Demand disaggregation parameters (annual FAF5 short tons -> daily operator pallets)
OPERATING_DAYS_PER_YEAR = 312.0  # 6 operating days/week
PEAK_DAY_FACTOR = 1.08           # Representative mid-week linehaul factor
NETWORK_MARKET_SHARE = 0.10      # 10% corridor share of consolidatable Middle Mile freight (~3,500 plt/day)
MIN_LINEHAUL_DIST_KM = 100.0     # Inter-city Middle Mile cutoff (excludes intra-CSA drayage <100 km)
PALLET_AVG_WEIGHT_MT = 0.45      # Reference GMA pallet weight (~990 lbs); refined per O-D via FAF5 $/ton
PALLET_WEIGHT_MIN_MT = 0.30      # Light cube-out retail/electronics pallets
PALLET_WEIGHT_MAX_MT = 0.90      # Dense weight-out paper/machinery pallets (weighs out 53' at >0.785 t/plt)
WAVE_SPLITS: tuple[tuple[str, int, float], ...] = (
    ("W1_AM", 4, 0.55),   # Wave 1 released at 04:00 (55% of daily volume)
    ("W2_PM", 16, 0.45),  # Wave 2 released at 16:00 (45% of daily volume)
)

# Variable pallet handling & SLA penalties
HANDLING_COST_PER_PALLET_LEG = 2.20   # Origin+dest forklift/scan/staging per leg
CARGO_INSURANCE_PER_PALLET_KM = 0.0015
HOLDING_COST_PER_PALLET_HOUR = 0.30   # Encourages timely cross-dock flow
LATE_PENALTY_PER_PALLET = 165.0       # Missed CPT wave (last-mile expedite recovery)
UNMET_PENALTY_PER_PALLET = 460.0      # Unmet demand / spill to emergency parcel carrier
LATE_TOLERANCE_HOURS = 4              # Max allowable late delivery past CPT


@dataclass(frozen=True)
class NodeSpec:
    """Physical logistics node mapped 1-to-1 to an official US FAF5 Zone."""

    node_id: str
    faf_code: int
    role: Literal["FC", "HUB", "DS"]
    short_name: str
    logistics_park: str
    lat: float
    lon: float
    # Hub-only attributes (ignored for FC/DS)
    fixed_daily_cost: float = 0.0
    sort_cost_per_pallet: float = 0.0
    sort_time_hours: int = 2
    slot_capacity_pallets_per_2h: float = 0.0
    daily_capacity_pallets: float = 0.0


@dataclass(frozen=True)
class VehicleSpec:
    """Calibrated Middle Mile vehicle class specification."""

    vehicle_id: str
    description: str
    is_own_fleet: bool
    is_team: bool
    cap_pallets: float
    cap_tons: float
    dispatch_fixed_cost: float
    empty_dispatch_fixed_cost: float
    running_cost_per_km: float
    fuel_cost_per_km: float
    empty_cost_multiplier: float
    daily_fleet_fixed_cost: float
    max_drive_hours: float
    max_duty_hours: float
    max_distance_km: float | None = None
    spot_arc_daily_cap: int | None = None


# ---------------------------------------------------------------------------
# 20-Node Core US Corridor (Northeast / Mid-Atlantic / Ohio Valley)
# ---------------------------------------------------------------------------
CORE_20_NODES: tuple[NodeSpec, ...] = (
    # --- 6 Fulfillment Centers (FCs) ---
    NodeSpec("FC_EWR", 341, "FC", "Newark-NJ", "Exit 8A / Cranbury, NJ", 40.3240, -74.4770),
    NodeSpec("FC_PHL", 421, "FC", "Philadelphia-PA", "Bensalem / Lower Bucks, PA", 40.1040, -74.9330),
    NodeSpec("FC_CMH", 393, "FC", "Columbus-OH", "Rickenbacker Logistics Park, OH", 39.8140, -82.9270),
    NodeSpec("FC_ORD", 171, "FC", "Chicago-IL", "Joliet / I-55 Intermodal, IL", 41.5250, -88.0810),
    NodeSpec("FC_IND", 182, "FC", "Indianapolis-IN", "Plainfield / I-70 Park, IN", 39.7040, -86.3990),
    NodeSpec("FC_CLT", 371, "FC", "Charlotte-NC", "Charlotte / I-85 Corridor, NC", 35.2270, -80.8430),
    # --- 5 Candidate Sortation Centers / Hubs ---
    NodeSpec(
        "HUB_MDT", 429, "HUB", "Harrisburg-PA", "Carlisle / I-81-I-76 Mega-Hub, PA",
        40.2010, -77.1890,
        fixed_daily_cost=7200.0, sort_cost_per_pallet=5.50, sort_time_hours=2,
        slot_capacity_pallets_per_2h=340.0, daily_capacity_pallets=1550.0,
    ),
    NodeSpec(
        "HUB_PIT", 422, "HUB", "Pittsburgh-PA", "Cranberry / I-76-I-79 Hub, PA",
        40.6860, -80.1080,
        fixed_daily_cost=5800.0, sort_cost_per_pallet=5.90, sort_time_hours=2,
        slot_capacity_pallets_per_2h=260.0, daily_capacity_pallets=1200.0,
    ),
    NodeSpec(
        "HUB_CLE", 392, "HUB", "Cleveland-OH", "Akron / Macedonia I-80 Hub, OH",
        41.2810, -81.5590,
        fixed_daily_cost=6000.0, sort_cost_per_pallet=5.80, sort_time_hours=2,
        slot_capacity_pallets_per_2h=280.0, daily_capacity_pallets=1250.0,
    ),
    NodeSpec(
        "HUB_BWI", 241, "HUB", "Baltimore-MD", "Sparrows Point / I-95 Hub, MD",
        39.2180, -76.4840,
        fixed_daily_cost=6400.0, sort_cost_per_pallet=6.10, sort_time_hours=2,
        slot_capacity_pallets_per_2h=280.0, daily_capacity_pallets=1300.0,
    ),
    NodeSpec(
        "HUB_ALB", 361, "HUB", "Albany-NY", "Rotterdam / I-87-I-90 Hub, NY",
        42.7850, -73.9630,
        fixed_daily_cost=5200.0, sort_cost_per_pallet=6.30, sort_time_hours=2,
        slot_capacity_pallets_per_2h=220.0, daily_capacity_pallets=1000.0,
    ),
    # --- 9 Delivery Stations (DSs) ---
    NodeSpec("DS_NYC", 363, "DS", "NewYork-NY", "Queens / Bronx Metro DS, NY", 40.7610, -73.8330),
    NodeSpec("DS_BOS", 251, "DS", "Boston-MA", "Milford / I-495 DS, MA", 42.1390, -71.5160),
    NodeSpec("DS_BDL", 91,  "DS", "Hartford-CT", "Windsor / I-91 DS, CT", 41.8520, -72.6430),
    NodeSpec("DS_DCA", 242, "DS", "Washington-MD", "Upper Marlboro / DC Metro DS, MD", 38.8160, -76.7490),
    NodeSpec("DS_RIC", 511, "DS", "Richmond-VA", "Chester / I-95 DS, VA", 37.3570, -77.4410),
    NodeSpec("DS_ORF", 512, "DS", "Norfolk-VA", "Suffolk / Hampton Roads DS, VA", 36.7280, -76.5830),
    NodeSpec("DS_BUF", 362, "DS", "Buffalo-NY", "Lancaster / I-90 DS, NY", 42.9000, -78.6700),
    NodeSpec("DS_DTW", 261, "DS", "Detroit-MI", "Romulus / I-94 DS, MI", 42.2220, -83.3960),
    NodeSpec("DS_CVG", 391, "DS", "Cincinnati-OH", "West Chester / I-75 DS, OH", 39.3350, -84.4050),
)

# ---------------------------------------------------------------------------
# Extra 10 Real US FAF5 Zones for 30-Node Scalability Stress Benchmark
# ---------------------------------------------------------------------------
EXTRA_10_NODES: tuple[NodeSpec, ...] = (
    # +2 FCs
    NodeSpec("FC_SDF", 212, "FC", "Louisville-KY", "Shepherdsville / I-65 FC, KY", 37.9880, -85.7160),
    NodeSpec("FC_MKE", 551, "FC", "Milwaukee-WI", "Kenosha / I-94 FC, WI", 42.5847, -87.8212),
    # +2 Candidate Hubs
    NodeSpec(
        "HUB_GSO", 372, "HUB", "Greensboro-NC", "Piedmont Triad / I-40-I-85 Hub, NC",
        36.0726, -79.7920,
        fixed_daily_cost=5600.0, sort_cost_per_pallet=5.90, sort_time_hours=2,
        slot_capacity_pallets_per_2h=260.0, daily_capacity_pallets=1200.0,
    ),
    NodeSpec(
        "HUB_ROC", 364, "HUB", "Rochester-NY", "Henrietta / I-90 Hub, NY",
        43.0600, -77.6150,
        fixed_daily_cost=5000.0, sort_cost_per_pallet=6.20, sort_time_hours=2,
        slot_capacity_pallets_per_2h=220.0, daily_capacity_pallets=1000.0,
    ),
    # +6 DSs
    NodeSpec("DS_RDU", 373, "DS", "Raleigh-NC", "Garner / I-40 DS, NC", 35.7113, -78.6142),
    NodeSpec("DS_GRR", 262, "DS", "GrandRapids-MI", "Wyoming / I-96 DS, MI", 42.9134, -85.7053),
    NodeSpec("DS_BNA", 472, "DS", "Nashville-TN", "La Vergne / I-24 DS, TN", 36.0156, -86.5819),
    NodeSpec("DS_PVD", 441, "DS", "Providence-RI", "Cranston / I-95 DS, RI", 41.7798, -71.4373),
    NodeSpec("DS_MHT", 331, "DS", "NewHampshire-NH", "Londonderry / I-93 DS, NH", 42.8651, -71.3739),
    NodeSpec("DS_CHS", 451, "DS", "Charleston-SC", "North Charleston / I-26 DS, SC", 32.8546, -79.9748),
)

EXTENDED_30_NODES: tuple[NodeSpec, ...] = CORE_20_NODES + EXTRA_10_NODES


def build_vehicle_catalog(
    fuel_multiplier: float = 1.0,
    spot_multiplier: float = 1.0,
) -> dict[str, VehicleSpec]:
    """Return calibrated vehicle specifications with optional fuel/spot shock multipliers."""
    fuel_delta_km = ATRI_FUEL_PER_KM * (fuel_multiplier - 1.0)

    own_53_running = ATRI_RUNNING_PER_KM + fuel_delta_km
    own_28_fuel = ATRI_FUEL_PER_KM * 0.72
    own_28_running = (ATRI_RUNNING_PER_KM * 0.78) + own_28_fuel * (fuel_multiplier - 1.0)

    # Spot one-way brokered rate = 1.48x ATRI all-in total (~$3.46/mi = $2.15/km: reflects carrier
    # deadhead risk + broker margin on imbalanced lanes, making balanced own-fleet hubs competitive)
    spot_base_per_km = ATRI_TOTAL_PER_KM * 1.48
    # Spot market shocks apply directly to total spot tariff (or diesel surcharge + market tightness)
    spot_running = spot_base_per_km * spot_multiplier

    # Team driver: 1.65x driver wage/benefit component + standard fuel/R&M/tires/tolls
    team_extra_driver_km = ATRI_DRIVER_PER_KM * 0.65
    team_running = ATRI_RUNNING_PER_KM + team_extra_driver_km + fuel_delta_km

    specs = (
        VehicleSpec(
            vehicle_id="OWN_53_SOLO",
            description="53ft Dry Van — Own Fleet (Solo FMCSA HOS)",
            is_own_fleet=True,
            is_team=False,
            cap_pallets=26.0,
            cap_tons=20.4,
            dispatch_fixed_cost=45.0,
            empty_dispatch_fixed_cost=20.0,
            running_cost_per_km=round(own_53_running, 5),
            fuel_cost_per_km=round(ATRI_FUEL_PER_KM * fuel_multiplier, 5),
            empty_cost_multiplier=0.92,  # ~12% less fuel burn + lower tire wear when empty
            daily_fleet_fixed_cost=165.76,  # $0.518/mi ownership * 320 mi/day
            max_drive_hours=HOS_MAX_DRIVE_SOLO_H,
            max_duty_hours=HOS_MAX_DUTY_WINDOW_H,
        ),
        VehicleSpec(
            vehicle_id="OWN_28_REGIONAL",
            description="28ft Pup / Regional Box — Own Fleet (Solo HOS)",
            is_own_fleet=True,
            is_team=False,
            cap_pallets=14.0,
            cap_tons=10.0,
            dispatch_fixed_cost=32.0,
            empty_dispatch_fixed_cost=16.0,
            running_cost_per_km=round(own_28_running, 5),
            fuel_cost_per_km=round(own_28_fuel * fuel_multiplier, 5),
            empty_cost_multiplier=0.93,
            daily_fleet_fixed_cost=115.00,
            max_drive_hours=6.5,
            max_duty_hours=9.0,
            max_distance_km=550.0,
        ),
        VehicleSpec(
            vehicle_id="SPOT_53_ONEWAY",
            description="53ft Dry Van — Spot/3PL Carrier (One-Way Solo HOS)",
            is_own_fleet=False,
            is_team=False,
            cap_pallets=26.0,
            cap_tons=20.4,
            dispatch_fixed_cost=round(95.0 * spot_multiplier, 2),
            empty_dispatch_fixed_cost=0.0,
            running_cost_per_km=round(spot_running, 5),
            fuel_cost_per_km=round(ATRI_FUEL_PER_KM * fuel_multiplier, 5),
            empty_cost_multiplier=1.0,
            daily_fleet_fixed_cost=0.0,
            max_drive_hours=HOS_MAX_DRIVE_SOLO_H,
            max_duty_hours=HOS_MAX_DUTY_WINDOW_H,
            spot_arc_daily_cap=8,
        ),
        VehicleSpec(
            vehicle_id="OWN_53_TEAM",
            description="53ft Dry Van — Own Fleet (Team Driver Sleeper HOS)",
            is_own_fleet=True,
            is_team=True,
            cap_pallets=26.0,
            cap_tons=20.4,
            dispatch_fixed_cost=55.0,
            empty_dispatch_fixed_cost=25.0,
            running_cost_per_km=round(team_running, 5),
            fuel_cost_per_km=round(ATRI_FUEL_PER_KM * fuel_multiplier, 5),
            empty_cost_multiplier=0.94,
            daily_fleet_fixed_cost=185.00,
            max_drive_hours=HOS_MAX_DRIVE_TEAM_H,
            max_duty_hours=24.0,
        ),
    )
    return {v.vehicle_id: v for v in specs}
