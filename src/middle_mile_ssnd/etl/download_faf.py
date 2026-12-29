"""ETL Step 1: Download and filter real US FAF5.7.1 (2018-2024) regional truck flows.

Downloads the official ORNL/BTS FAF5.7.1_2018-2024.zip archive, cross-validates all
selected FAF5 zone codes against FAF5_metadata.xlsx, filters to domestic truck
(dms_mode == 1) and consolidatable Middle Mile SCTG commodity classes, and writes
clean corridor flow tables to data/processed/.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import openpyxl
import pandas as pd
import requests

from middle_mile_ssnd.etl.config import (
    CORE_20_NODES,
    DATA_PROCESSED_DIR,
    DATA_RAW_DIR,
    EXTENDED_30_NODES,
    FAF5_LOCAL_ZIP,
    FAF5_ZIP_URL,
    MIDDLE_MILE_SCTG_CODES,
    NodeSpec,
)


def download_faf5_archive(force: bool = False) -> Path:
    """Download official FAF5.7.1_2018-2024.zip from ORNL/BTS if not cached."""
    DATA_RAW_DIR.mkdir(parents=True, exist_ok=True)
    if FAF5_LOCAL_ZIP.exists() and FAF5_LOCAL_ZIP.stat().st_size > 100_000_000 and not force:
        print(f"[FAF5] Using cached archive: {FAF5_LOCAL_ZIP} ({FAF5_LOCAL_ZIP.stat().st_size / 1e6:.1f} MB)")
        return FAF5_LOCAL_ZIP

    print(f"[FAF5] Downloading {FAF5_ZIP_URL} ...")
    tmp_path = FAF5_LOCAL_ZIP.with_suffix(".zip.part")
    with requests.get(FAF5_ZIP_URL, stream=True, timeout=120) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("Content-Length", 0))
        downloaded = 0
        with open(tmp_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    f.write(chunk)
                    downloaded += len(chunk)
        print(f"[FAF5] Download complete: {downloaded / 1e6:.1f} MB (expected {total / 1e6:.1f} MB)")
    tmp_path.replace(FAF5_LOCAL_ZIP)
    return FAF5_LOCAL_ZIP


def parse_faf5_zone_metadata(zf: zipfile.ZipFile) -> dict[int, str]:
    """Read official FAF5 domestic zone codes and descriptions from FAF5_metadata.xlsx."""
    meta_names = [n for n in zf.namelist() if n.lower().endswith(".xlsx") and "meta" in n.lower()]
    if not meta_names:
        raise FileNotFoundError(f"FAF5 metadata workbook not found inside zip: {zf.namelist()}")

    with zf.open(meta_names[0]) as fh:
        wb = openpyxl.load_workbook(fh, read_only=True, data_only=True)
        zone_sheet = None
        for name in wb.sheetnames:
            if "zone" in name.lower() and "domestic" in name.lower():
                zone_sheet = wb[name]
                break
        if zone_sheet is None:
            for name in wb.sheetnames:
                if "zone" in name.lower() or "orig" in name.lower():
                    zone_sheet = wb[name]
                    break
        if zone_sheet is None:
            raise ValueError(f"Could not locate FAF Zone sheet in {wb.sheetnames}")

        zones: dict[int, str] = {}
        for row in zone_sheet.iter_rows(values_only=True):
            if not row or row[0] is None:
                continue
            raw_code = str(row[0]).strip()
            if raw_code.isdigit():
                code = int(raw_code)
                desc = str(row[1]).strip() if len(row) > 1 and row[1] is not None else ""
                zones[code] = desc
        wb.close()
    return zones


def extract_corridor_flows(
    nodes: tuple[NodeSpec, ...] = EXTENDED_30_NODES,
    output_csv: Path | None = None,
    metadata_json: Path | None = None,
) -> pd.DataFrame:
    """Extract and validate 2024 truck O-D flows for the specified FAF5 zones."""
    DATA_PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = download_faf5_archive()

    zone_codes = {n.faf_code for n in nodes}
    sctg_codes = set(MIDDLE_MILE_SCTG_CODES.keys())

    with zipfile.ZipFile(zip_path, "r") as zf:
        official_zones = parse_faf5_zone_metadata(zf)
        missing = sorted(c for c in zone_codes if c not in official_zones)
        if missing:
            raise ValueError(f"Invalid FAF5 zone codes not in official metadata: {missing}")

        print(f"[FAF5] Validated all {len(zone_codes)} FAF5 zone codes against FAF5_metadata.xlsx.")

        csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        if not csv_names:
            raise FileNotFoundError(f"No CSV data file found inside {zip_path}: {zf.namelist()}")
        csv_name = csv_names[0]
        print(f"[FAF5] Streaming and filtering {csv_name} (dms_mode==1, SCTG Middle Mile, 2024)...")

        chunks: list[pd.DataFrame] = []
        usecols = [
            "dms_orig",
            "dms_dest",
            "dms_mode",
            "sctg2",
            "trade_type",
            "tons_2024",
            "value_2024",
            "tmiles_2024",
        ]
        with zf.open(csv_name) as fh:
            for chunk in pd.read_csv(fh, usecols=usecols, chunksize=250_000):
                # Domestic truck (dms_mode == 1), domestic trade (trade_type == 1),
                # origin & destination inside selected FAF5 corridor, consolidatable SCTG
                mask = (
                    (chunk["dms_mode"] == 1)
                    & (chunk["trade_type"] == 1)
                    & (chunk["dms_orig"].isin(zone_codes))
                    & (chunk["dms_dest"].isin(zone_codes))
                    & (chunk["dms_orig"] != chunk["dms_dest"])
                    & (chunk["sctg2"].isin(sctg_codes))
                    & (chunk["tons_2024"] > 0)
                )
                filtered = chunk.loc[mask]
                if not filtered.empty:
                    chunks.append(filtered)

    if not chunks:
        raise RuntimeError("No FAF5.7.1 rows matched the corridor and SCTG filter.")

    df = pd.concat(chunks, ignore_index=True)

    # Aggregate across selected SCTG commodities to O-D level (preserving breakdown too)
    od_df = (
        df.groupby(["dms_orig", "dms_dest"], as_index=False)
        .agg(
            tons_2024_kshort=("tons_2024", "sum"),       # FAF5 reports thousands of short tons
            value_2024_musd=("value_2024", "sum"),       # Millions of USD
            tmiles_2024_m=("tmiles_2024", "sum"),        # Millions of ton-miles
            sctg_count=("sctg2", "nunique"),
        )
        .sort_values(["dms_orig", "dms_dest"])
        .reset_index(drop=True)
    )

    # Attach official zone labels & node IDs
    code_to_node = {n.faf_code: n for n in nodes}
    od_df["orig_node"] = od_df["dms_orig"].map(lambda c: code_to_node[c].node_id)
    od_df["dest_node"] = od_df["dms_dest"].map(lambda c: code_to_node[c].node_id)
    od_df["orig_faf_name"] = od_df["dms_orig"].map(official_zones)
    od_df["dest_faf_name"] = od_df["dms_dest"].map(official_zones)

    sctg_summary = (
        df.groupby("sctg2", as_index=False)
        .agg(tons_2024_kshort=("tons_2024", "sum"), value_2024_musd=("value_2024", "sum"))
        .sort_values("tons_2024_kshort", ascending=False)
    )
    sctg_summary["sctg_desc"] = sctg_summary["sctg2"].map(MIDDLE_MILE_SCTG_CODES)

    out_csv = output_csv or (DATA_PROCESSED_DIR / f"faf5_corridor_flows_{len(nodes)}.csv")
    od_df.to_csv(out_csv, index=False)

    out_sctg = DATA_PROCESSED_DIR / f"faf5_sctg_breakdown_{len(nodes)}.csv"
    sctg_summary.to_csv(out_sctg, index=False)

    meta_out = metadata_json or (DATA_PROCESSED_DIR / f"faf5_zones_verified_{len(nodes)}.json")
    verified_payload = {
        str(n.faf_code): {
            "node_id": n.node_id,
            "role": n.role,
            "official_faf5_name": official_zones[n.faf_code],
            "logistics_park": n.logistics_park,
            "lat": n.lat,
            "lon": n.lon,
        }
        for n in nodes
    }
    meta_out.write_text(json.dumps(verified_payload, indent=2), encoding="utf-8")

    print(
        f"[FAF5] Saved {len(od_df)} O-D pairs ({od_df['tons_2024_kshort'].sum():,.1f}k short tons/yr) "
        f"to {out_csv}"
    )
    return od_df


def run_faf_etl() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Run FAF5.7.1 ETL for both the 20-node core corridor and 30-node scalability corridor."""
    df_20 = extract_corridor_flows(CORE_20_NODES)
    df_30 = extract_corridor_flows(EXTENDED_30_NODES)
    return df_20, df_30


if __name__ == "__main__":
    run_faf_etl()
