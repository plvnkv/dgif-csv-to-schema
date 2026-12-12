from collections import defaultdict
import json
from pathlib import Path
import sqlite3

from .geopackage import ASSOCIATION_FIELDS, ASSOCIATION_TABLE


def write_json_schema(db: sqlite3.Connection, target: Path) -> None:
    """Describe the physical schema using the same catalogs that QGIS reads."""
    db.row_factory = sqlite3.Row
    geometries = {}
    for row in db.execute("SELECT * FROM gpkg_geometry_columns"):
        geometry = dict(row)
        geometries[geometry.pop("table_name")] = geometry
    objects = defaultdict(list)
    for row in db.execute("""
        SELECT tbl_name, type, name, sql FROM sqlite_schema
        WHERE type IN ('index', 'trigger') AND sql IS NOT NULL ORDER BY type, name
    """):
        objects[row["tbl_name"]].append({
            "type": row["type"], "name": row["name"], "sql": row["sql"],
        })

    tables = []
    for entry in db.execute("""
        SELECT c.table_name AS name, c.identifier AS display_name, c.data_type,
               c.description, s.sql AS create_sql
        FROM gpkg_contents AS c JOIN sqlite_schema AS s
        ON s.name = c.table_name AND s.type = 'table'
        ORDER BY c.table_name
    """):
        table = dict(entry)
        name = table["name"]
        table["geometry"] = geometries.get(name)
        table["columns"] = []
        for row in db.execute("""
            SELECT p.name, p.type, NOT (p."notnull" OR p.pk) AS nullable,
                   p.pk AS primary_key, p.dflt_value AS default_sql,
                   m.name AS alias, m.title, m.description, m.constraint_name AS domain
            FROM pragma_table_info(?) AS p
            LEFT JOIN gpkg_data_columns AS m ON m.table_name = ? AND m.column_name = p.name
            ORDER BY p.cid
        """, (name, name)):
            column = dict(row)
            column["nullable"] = bool(column["nullable"])
            column["primary_key"] = bool(column["primary_key"])
            table["columns"].append(column)
        table["foreign_keys"] = [dict(row) for row in db.execute("""
            SELECT "from" AS column, "table" AS referenced_table, "to" AS referenced_column,
                   on_update, on_delete
            FROM pragma_foreign_key_list(?) ORDER BY id, seq
        """, (name,))]
        table["indexes_and_triggers"] = objects.get(name, [])
        tables.append(table)

    domains = {}
    for row in db.execute("""
        SELECT c.*, d.description AS value_description
        FROM gpkg_data_column_constraints c
        LEFT JOIN dgif_domain_descriptions d
          ON c.constraint_name = d.domain_name AND c.value = d.value
        ORDER BY c.constraint_name, c.value
    """):
        name = row["constraint_name"]
        if row["constraint_type"] == "enum":
            domain = domains.setdefault(name, {"type": "enum", "values": []})
            entry = {"value": row["value"], "label": row["description"]}
            if row["value_description"]:
                entry["description"] = row["value_description"]
            domain["values"].append(entry)
        else:
            domains[name] = {
                "type": "range", "description": row["description"],
                "min": row["min"], "min_inclusive": bool(row["min_is_inclusive"]),
                "max": row["max"], "max_inclusive": bool(row["max_is_inclusive"]),
            }

    associations = []
    if any(
        table["name"] == ASSOCIATION_TABLE
        and set(ASSOCIATION_FIELDS).issubset(column["name"] for column in table["columns"])
        for table in tables
    ):
        fields = ", ".join(ASSOCIATION_FIELDS)
        associations = [dict(row) for row in db.execute(
            f"SELECT {fields} FROM {ASSOCIATION_TABLE} ORDER BY fid"
        )]
    schema = {
        "schema_version": 1,
        "geopackage_user_version": db.execute("PRAGMA user_version").fetchone()[0],
        "spatial_reference_systems": [dict(row) for row in db.execute(
            "SELECT * FROM gpkg_spatial_ref_sys ORDER BY srs_id"
        )],
        "tables": tables,
        "domains": domains,
        "associations": associations,
    }
    with target.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(schema, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
