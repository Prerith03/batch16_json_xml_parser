##############################################################################
# Script_name: parse_json_telemetry.py
#
# Objective: This script is designed to ingest nested JSON cold-chain sensor
# telemetry from refrigerated shipments. It flattens each shipment's readings
# into one row per reading, flags temperature excursions outside the
# configured safe range and loads the rows idempotently into PostgreSQL.
#
# Created by: Prerith M Philipose
#
# Created on: 18-12-2026
#
# Modified on: 18-12-2026
#
# Modified by: Prerith M Philipose
#
##############################################################################

# PSEUDOCODE:
# 1. Read database credentials, file paths and safe temperature limits from the INI configuration file.
# 2. Set up logging to the terminal and log file, connect to PostgreSQL and create the staging tables.
# 3. Load the JSON file, trapping missing or malformed files without crashing.
# 4. Flatten each shipment's nested readings into one record per reading, using defensive key lookups.
# 5. Mark each reading SAFE or EXCURSION_BREACH against the configured minimum and maximum temperature.
# 6. In one transaction: truncate the staging table and insert all flattened rows.
# 7. Log the rows persisted and the number of excursions detected.

import configparser
import json
import sys
from pathlib import Path

import pandas as pd
from sqlalchemy import URL, create_engine, text

from run_logging import configure_run_logging

# ----------------------------------------------------------------------
# Configuration, logging, database engine
# ----------------------------------------------------------------------

# Project root = parent of src/, so the script runs from any folder
BASE_DIR = Path(__file__).resolve().parent.parent

config = configparser.ConfigParser()
config.read(BASE_DIR / "config" / "settings.ini")

db = config["database"]
paths = config["paths"]
compliance = config["compliance"]

JSON_INPUT_FILE = BASE_DIR / paths["json_input_file"]
SQL_INIT_FILE = BASE_DIR / paths["sql_init_file"]
LOG_FILE = BASE_DIR / paths["log_file"]

MIN_SAFE_TEMP_C = compliance.getfloat("min_safe_temp_c")
MAX_SAFE_TEMP_C = compliance.getfloat("max_safe_temp_c")

log = configure_run_logging(LOG_FILE, "parse_json_telemetry")

# URL.create handles special characters (like @) in the password safely
engine = create_engine(URL.create(
    "postgresql+psycopg2",
    username=db["user"],
    password=db["password"],
    host=db["host"],
    port=int(db["port"]),
    database=db["dbname"],
))

COLUMNS = [
    "shipment_id", "carrier_name", "origin_hub", "destination_site",
    "sensor_timestamp", "temp_celsius", "compliance_status",
]


def init_schema() -> None:
    """Run the DDL script so the staging tables exist before ingestion."""
    ddl = SQL_INIT_FILE.read_text()
    with engine.begin() as conn:
        conn.exec_driver_sql(ddl)
    log.info("Database schema verified/created from %s", SQL_INIT_FILE.name)


# ----------------------------------------------------------------------
# Safe ingestion
# ----------------------------------------------------------------------

def load_json_file(path: Path):
    """Return the parsed JSON, or None if the file is missing or malformed."""
    try:
        # utf-8-sig also tolerates a byte-order mark added by some editors
        with path.open("r", encoding="utf-8-sig") as f:
            return json.load(f)
    except FileNotFoundError:
        log.error("JSON input file not found: %s", path)
    except json.JSONDecodeError as err:
        log.error("Malformed JSON in %s: %s", path.name, err)
    return None


# ----------------------------------------------------------------------
# Flattening and cold-chain rule
# ----------------------------------------------------------------------

def classify_temperature(temp_c: float) -> str:
    """Flag readings outside the configured safe window."""
    if temp_c < MIN_SAFE_TEMP_C or temp_c > MAX_SAFE_TEMP_C:
        return "EXCURSION_BREACH"
    return "SAFE"


def flatten_shipments(shipments: list) -> pd.DataFrame:
    """Turn nested shipments (1 header -> many readings) into one row per reading."""
    records = []
    for item in shipments:
        shipment_id = item.get("shipment_id")
        if not shipment_id:
            log.warning("Skipping a shipment without shipment_id")
            continue

        # Defensive lookups: a missing or null parent dict must not crash the run
        carrier_name = (item.get("carrier") or {}).get("name", "UNKNOWN")
        route = item.get("route") or {}
        origin_hub = route.get("origin_hub", "UNKNOWN")
        destination_site = route.get("destination_site", "UNKNOWN")

        for reading in item.get("readings") or []:
            timestamp = reading.get("timestamp")
            temp = reading.get("temp_celsius")
            try:
                temp = float(temp)
            except (TypeError, ValueError):
                log.warning("Skipping unreadable temperature in %s: %r", shipment_id, reading)
                continue
            if timestamp is None:
                log.warning("Skipping reading without timestamp in %s", shipment_id)
                continue

            records.append({
                "shipment_id": shipment_id,
                "carrier_name": carrier_name,
                "origin_hub": origin_hub,
                "destination_site": destination_site,
                "sensor_timestamp": timestamp,
                "temp_celsius": temp,
                "compliance_status": classify_temperature(temp),
            })

    df = pd.DataFrame(records, columns=COLUMNS)
    df["sensor_timestamp"] = pd.to_datetime(df["sensor_timestamp"])
    return df


# ----------------------------------------------------------------------
# Idempotent persistence
# ----------------------------------------------------------------------

def persist(df: pd.DataFrame) -> None:
    """Truncate and reload the staging table inside ONE transaction."""
    with engine.begin() as conn:
        # RESTART IDENTITY keeps record_id starting from 1 on every run
        conn.execute(text("TRUNCATE TABLE stg_json_cold_chain RESTART IDENTITY"))
        df.to_sql("stg_json_cold_chain", con=conn, if_exists="append", index=False)

    excursions = int((df["compliance_status"] == "EXCURSION_BREACH").sum())
    log.info("Loaded %d row(s) into stg_json_cold_chain; %d excursion(s) detected", len(df), excursions)


def main() -> int:
    log.info("Step 1/4: Initialize database schema")
    init_schema()

    log.info("Step 2/4: Read and validate JSON telemetry")
    shipments = load_json_file(JSON_INPUT_FILE)
    if shipments is None:
        return 1  # already logged; stop cleanly without a traceback
    if not isinstance(shipments, list):
        log.error("Expected a JSON list of shipments, got %s", type(shipments).__name__)
        return 1

    log.info("Step 3/4: Flatten shipment readings")
    df = flatten_shipments(shipments)
    log.info("Flattened %d shipment(s) into %d reading row(s)", len(shipments), len(df))

    if df.empty:
        # Do not truncate the table when there is nothing to load
        log.warning("No valid readings found; table left unchanged")
        return 1

    log.info("Step 4/4: Load telemetry rows into the staging table")
    persist(df)
    log.info("JSON telemetry ingestion completed successfully")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        log.exception("JSON parser failed")
        sys.exit(1)