##############################################################################
# Script_name: parse_xml_asn.py
#
# Objective: This script is designed to ingest a supplier Advance Shipping
# Notice (ASN) in XML format. It reads the root and header attributes,
# flattens the nested line items, calculates each line total and loads the
# rows idempotently into PostgreSQL.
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
# 1. Read database credentials and file paths from the INI configuration file.
# 2. Set up logging to the terminal and log file, connect to PostgreSQL and create the staging tables.
# 3. Parse the XML file, trapping missing or malformed documents without crashing.
# 4. Read asn_id and supplier from the root attributes and dispatch_date from the ShipmentHeader.
# 5. Read each Item, cast shipped_vials and unit_cost_usd to numbers and calculate line_total_usd.
# 6. In one transaction: truncate the staging table and insert all line items.
# 7. Log the rows loaded and the total shipment valuation.

import configparser
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pandas as pd
from sqlalchemy import URL, create_engine, text

from run_logging import configure_run_logging

# ----------------------------------------------------------------------
# Configuration, logging, database engine
# ----------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent.parent

config = configparser.ConfigParser()
config.read(BASE_DIR / "config" / "settings.ini")

db = config["database"]
paths = config["paths"]

XML_INPUT_FILE = BASE_DIR / paths["xml_input_file"]
SQL_INIT_FILE = BASE_DIR / paths["sql_init_file"]
LOG_FILE = BASE_DIR / paths["log_file"]

log = configure_run_logging(LOG_FILE, "parse_xml_asn")

engine = create_engine(URL.create(
    "postgresql+psycopg2",
    username=db["user"],
    password=db["password"],
    host=db["host"],
    port=int(db["port"]),
    database=db["dbname"],
))

COLUMNS = [
    "asn_id", "supplier_name", "dispatch_date", "drug_code", "batch_no",
    "shipped_vials", "unit_cost_usd", "line_total_usd",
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

def load_xml_root(path: Path):
    """Return the XML root element, or None if the file is missing or malformed."""
    try:
        return ET.parse(path).getroot()
    except FileNotFoundError:
        log.error("XML input file not found: %s", path)
    except ET.ParseError as err:
        log.error("Malformed XML in %s: %s", path.name, err)
    return None


# ----------------------------------------------------------------------
# Attribute and child-element extraction, line-item flattening
# ----------------------------------------------------------------------

def flatten_asn(root: ET.Element) -> pd.DataFrame:
    """Turn one ASN (1 header -> many items) into one row per line item."""
    # Attributes sit on the tag itself, so use .get()
    asn_id = root.get("asn_id")
    supplier_name = root.get("supplier")

    header = root.find("ShipmentHeader")
    dispatch_date = header.get("dispatch_date") if header is not None else None

    # These three columns are NOT NULL in the table, so fail clearly if absent
    if not (asn_id and supplier_name and dispatch_date):
        raise ValueError("ASN is missing asn_id, supplier or dispatch_date")

    records = []
    for item in root.findall("./Items/Item"):
        # Values live in child elements, so use .findtext()
        drug_code = item.findtext("drug_code", default="").strip()
        batch_no = item.findtext("batch_no", default="").strip()
        try:
            shipped_vials = int(item.findtext("shipped_vials", default="").strip())
            unit_cost_usd = float(item.findtext("unit_cost_usd", default="").strip())
        except ValueError:
            log.warning("Skipping item with invalid number(s): drug_code=%r", drug_code)
            continue
        if not drug_code or not batch_no:
            log.warning("Skipping item with missing drug_code or batch_no")
            continue

        records.append({
            "asn_id": asn_id,
            "supplier_name": supplier_name,
            "dispatch_date": dispatch_date,
            "drug_code": drug_code,
            "batch_no": batch_no,
            "shipped_vials": shipped_vials,
            "unit_cost_usd": unit_cost_usd,
            "line_total_usd": round(shipped_vials * unit_cost_usd, 2),
        })

    df = pd.DataFrame(records, columns=COLUMNS)
    df["dispatch_date"] = pd.to_datetime(df["dispatch_date"]).dt.date
    return df


# ----------------------------------------------------------------------
# Idempotent persistence
# ----------------------------------------------------------------------

def persist(df: pd.DataFrame) -> None:
    """Truncate and reload the staging table inside ONE transaction."""
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE TABLE stg_xml_supplier_asn RESTART IDENTITY"))
        df.to_sql("stg_xml_supplier_asn", con=conn, if_exists="append", index=False)

    total_value = round(float(df["line_total_usd"].sum()), 2)
    log.info("Loaded %d row(s) into stg_xml_supplier_asn; total shipment value $%s",
             len(df), f"{total_value:,.2f}")


def main() -> int:
    log.info("Step 1/4: Initialize database schema")
    init_schema()

    log.info("Step 2/4: Read and validate XML ASN")
    root = load_xml_root(XML_INPUT_FILE)
    if root is None:
        return 1  # already logged; stop cleanly without a traceback

    log.info("Step 3/4: Flatten ASN line items")
    df = flatten_asn(root)
    log.info("Flattened ASN %s into %d line item(s)", root.get("asn_id"), len(df))

    if df.empty:
        # Do not truncate the table when there is nothing to load
        log.warning("No valid line items found; table left unchanged")
        return 1

    log.info("Step 4/4: Load ASN rows into the staging table")
    persist(df)
    log.info("XML ASN ingestion completed successfully")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        log.exception("XML parser failed")
        sys.exit(1)
