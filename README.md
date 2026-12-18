# batch16-json-xml-parser

Parses nested JSON cold-chain telemetry and XML supplier ASN feeds into PostgreSQL staging tables.

## Setup
1. `pip install -r requirements.txt`
2. Copy `config/settings.example.ini` to `config/settings.ini` and enter real DB credentials.

## Run
```bash
python src/parse_json_telemetry.py
python src/parse_xml_asn.py
```

## Expected result
- `stg_json_cold_chain`: 4 rows (2 SAFE, 2 EXCURSION_BREACH)
- `stg_xml_supplier_asn`: 3 rows, total ASN value $162,600.00