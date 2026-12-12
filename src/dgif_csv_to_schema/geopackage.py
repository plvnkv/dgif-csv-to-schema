from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import sqlite3
import sys

from .model import (
    ASSOCIATION_COLUMNS,
    Attribute,
    Concept,
    Dictionary,
    DomainValue,
    ModelError,
    inherited_attributes,
    load_classes,
    load_concepts,
    load_enumerations,
    read_csv,
)


CORE_SQL = """
PRAGMA application_id = 1196444487;
PRAGMA user_version = 10400;
PRAGMA foreign_keys = ON;

CREATE TABLE gpkg_spatial_ref_sys (
    srs_name TEXT NOT NULL,
    srs_id INTEGER PRIMARY KEY,
    organization TEXT NOT NULL,
    organization_coordsys_id INTEGER NOT NULL,
    definition TEXT NOT NULL,
    description TEXT
);
CREATE TABLE gpkg_contents (
    table_name TEXT NOT NULL PRIMARY KEY,
    data_type TEXT NOT NULL,
    identifier TEXT UNIQUE,
    description TEXT DEFAULT '',
    last_change DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    min_x DOUBLE,
    min_y DOUBLE,
    max_x DOUBLE,
    max_y DOUBLE,
    srs_id INTEGER REFERENCES gpkg_spatial_ref_sys(srs_id)
);
CREATE TABLE gpkg_geometry_columns (
    table_name TEXT NOT NULL UNIQUE REFERENCES gpkg_contents(table_name),
    column_name TEXT NOT NULL,
    geometry_type_name TEXT NOT NULL,
    srs_id INTEGER NOT NULL REFERENCES gpkg_spatial_ref_sys(srs_id),
    z TINYINT NOT NULL,
    m TINYINT NOT NULL,
    PRIMARY KEY (table_name, column_name)
);
CREATE TABLE gpkg_extensions (
    table_name TEXT,
    column_name TEXT,
    extension_name TEXT NOT NULL,
    definition TEXT NOT NULL,
    scope TEXT NOT NULL,
    UNIQUE (table_name, column_name, extension_name)
);
CREATE TABLE gpkg_data_columns (
    table_name TEXT NOT NULL REFERENCES gpkg_contents(table_name),
    column_name TEXT NOT NULL,
    name TEXT,
    title TEXT,
    description TEXT,
    mime_type TEXT,
    constraint_name TEXT,
    PRIMARY KEY (table_name, column_name),
    UNIQUE (table_name, name)
);
CREATE TABLE gpkg_data_column_constraints (
    constraint_name TEXT NOT NULL,
    constraint_type TEXT NOT NULL,
    value TEXT,
    min NUMERIC,
    min_is_inclusive BOOLEAN,
    max NUMERIC,
    max_is_inclusive BOOLEAN,
    description TEXT,
    UNIQUE (constraint_name, constraint_type, value)
);
INSERT INTO gpkg_extensions VALUES
    ('gpkg_data_columns', NULL, 'gpkg_schema',
        'https://www.geopackage.org/spec140/#extension_schema', 'read-write'),
    ('gpkg_data_column_constraints', NULL, 'gpkg_schema',
        'https://www.geopackage.org/spec140/#extension_schema', 'read-write');
"""

WGS84 = (
    'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563]],'
    'PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433],'
    'AXIS["Latitude",NORTH],AXIS["Longitude",EAST],AUTHORITY["EPSG","4326"]]'
)

GEOMETRY_TYPES = (
    "GEOMETRY", "POINT", "MULTIPOINT", "LINESTRING", "MULTILINESTRING",
    "POLYGON", "MULTIPOLYGON", "GEOMETRYCOLLECTION",
)
MODEL_GEOMETRIES = {
    "GM_Point": "POINT",
    "GM_MultiPoint": "MULTIPOINT",
    "GM_Curve": "GEOMETRY",
    "GM_MultiCurve": "GEOMETRY",
    "GM_Surface": "GEOMETRY",
    "GM_MultiSurface": "GEOMETRY",
}
INTERVAL_TYPES = {
    "IntegerInterval", "MeasureInterval", "AngleMeasure", "ElevationMeasure",
    "HeightMeasure", "HydroVertDimInterval", "HydroClearRef",
}
MEASURE_TYPES = {
    "Measure", "AngleMeasure", "ElevationMeasure", "HeightMeasure", "HydroVertDim",
    "MeasureInterval", "HydroVertDimInterval", "HydroClearRef",
}
STRUCTURED_TYPES = {"CI_Contact", "CI_Citation", "CI_ResponsibleParty"}
TEXT_TYPES = {
    "CharacterString", "GM_Solid", "GM_MultiSolid", "GeoNameInfo_iso15924ScriptCode",
    "GeoNameInfo_languageCode", "GeoNameInfo_languageDialectCode",
}

INT_MAX = 2**63 - 1
RANGES = {
    "Count": (0, INT_MAX),
    "CountInterval": (0, INT_MAX),
    "IntegerNonNegative": (0, INT_MAX),
    "Integer0to359": (0, 359),
    "IntegerNonNeg0to120": (0, 120),
    "RealNonNegative": (0, sys.float_info.max),
    "RealNonNegInterval": (0, sys.float_info.max),
    "RealNonNeg359": (0, 359),
    "RealNonNeg359r9": (0, 359.9),
    "RealNonNeg360": (0, 360),
    "RealNonNegInterval360": (0, 360),
    "RealNonNegInterval100": (0, 100),
    "Realm180to180": (-180, 180),
    "RealNonNeg0r00to4r99": (0, 4.99),
}


def identifier(name: str) -> str:
    if not name or "\0" in name:
        raise ModelError(f"Invalid SQLite identifier {name!r}")
    return '"' + name.replace('"', '""') + '"'


def literal(value: str) -> str:
    if "\0" in value:
        raise ModelError("Domain names may not contain NUL characters")
    return "'" + value.replace("'", "''") + "'"


@dataclass(frozen=True)
class Column:
    name: str
    sql_type: str
    description: str
    title: str = ""
    domain: str | None = None
    required: bool = False
    default: str | None = None
    alias: str = ""

    def definition(self) -> str:
        name = identifier(self.name)
        sql = f"{name} {self.sql_type}"
        if self.required:
            sql += " NOT NULL"
        if self.default is not None:
            sql += f" DEFAULT ({self.default})"
        if self.sql_type == "BOOLEAN":
            sql += f" CHECK ({name} IN (0, 1))"
        elif self.sql_type == "INTEGER":
            sql += f" CHECK ({name} IS NULL OR typeof({name}) = 'integer')"
        elif self.sql_type == "REAL":
            sql += f" CHECK ({name} IS NULL OR typeof({name}) IN ('integer', 'real'))"
        return sql


UTC_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
AUDIT_COLUMNS = (
    Column("createdAt", "DATETIME", "Record creation timestamp in UTC.", default=UTC_NOW),
    Column("updatedAt", "DATETIME", "Last record update timestamp in UTC.", default=UTC_NOW),
    Column("createdBy", "TEXT", "Account or name of the record creator."),
    Column("updatedBy", "TEXT", "Account or name of the last record editor."),
)
ID_COLUMN = Column("fid", "INTEGER", "Automatically assigned unique row identifier.")
OWNER_COLUMN = Column("owner_id", "INTEGER", "Identifier (fid) of the parent record.")


@dataclass
class Layout:
    columns: list[Column]
    checks: list[str]
    geometry: tuple[str, str] | None = None
    geometry_metadata: Column | None = None


def attribute_layout(
    attr: Attribute,
    concept: Concept,
    enumerations: dict[str, dict[str, DomainValue]],
    geometry_type: str | None,
    *,
    repeated: bool = False,
) -> Layout:
    name = attr.name
    datatype = attr.datatype.removesuffix("Meta")
    source_type = concept.datatype
    upper = "*" if attr.maximum is None else attr.maximum
    details = f"DGIF: {attr.code or name} · {attr.datatype} · {attr.minimum}..{upper}"
    comment = "\n\n".join(filter(None, (concept.description, details)))
    required = repeated or attr.minimum > 0
    nil_reason = attr.datatype.endswith("Meta") or datatype.endswith("Reason")
    range_domain = source_type.lower() if source_type in RANGES else None
    columns = []
    checks = []
    geometry = None

    def part(suffix: str, sql_type: str, purpose: str, domain: str | None = None) -> str:
        column = f"{name}__{suffix}"
        alias = f"{concept.alias} · {suffix}" if concept.alias else ""
        columns.append(Column(column, sql_type, comment + "\n\n" + purpose,
                              title=alias, domain=domain, alias=alias))
        return identifier(column)

    if datatype == "GeometryInfo" and geometry_type:
        geometry = name, geometry_type
        values = [identifier(name)]
    elif datatype in MODEL_GEOMETRIES:
        geometry = name, MODEL_GEOMETRIES[datatype]
        values = [identifier(name)]
    elif datatype in INTERVAL_TYPES:
        integer_bounds = datatype == "IntegerInterval" or source_type == "Integer0to359"
        sql_type = "INTEGER" if integer_bounds else "REAL"
        low = part("lower", sql_type, "Lower bound.", range_domain)
        high = part("upper", sql_type, "Upper bound.", range_domain)
        closure_domain = "intervalclosuretype" if "intervalClosureType" in enumerations else None
        closure = part("closure", "TEXT", "Interval closure.", closure_domain)
        values = [low, high]
        checks.append(f"{low} <= {high}")
        checks.append(f"({closure} IS NOT NULL) = ({low} IS NOT NULL OR {high} IS NOT NULL)")
        if datatype == "ElevationMeasure" and "verticalDatum" in enumerations:
            part("verticalDatum", "TEXT", "Vertical datum.", "verticaldatum")
    else:
        domain = datatype.lower() if datatype in enumerations else range_domain
        if datatype in enumerations or datatype in TEXT_TYPES or datatype in STRUCTURED_TYPES:
            sql_type = "TEXT"
        elif datatype == "Boolean":
            sql_type = "BOOLEAN"
        elif datatype in {"Integer", "Index"}:
            sql_type = "INTEGER"
        elif datatype in {"Real", "Measure", "HydroVertDim", "HorizPosAccuracyReason",
                          "VertPosAccuracyReason"}:
            sql_type = "REAL"
        else:
            raise ModelError(f"{name}: unsupported model datatype {attr.datatype}")
        if datatype in STRUCTURED_TYPES:
            comment += "\n\nISO metadata structure stored as JSON text."
        if datatype in {"GM_Solid", "GM_MultiSolid"}:
            comment += "\n\nSolid geometry stored as text because it has no core GeoPackage type."
        columns.append(Column(name, sql_type, comment, concept.title, domain,
                              required and not nil_reason, alias=concept.alias))
        values = [identifier(name)]

    if datatype in MEASURE_TYPES:
        part("unit", "TEXT", "Unit of measure.")
    present = " OR ".join(f"{value} IS NOT NULL" for value in values)
    if nil_reason and "valueNilReason" in enumerations:
        reason = part("nilReason", "TEXT", "Reason for a missing DGIF value.", "valuenilreason")
        checks.append(f"NOT ({reason} IS NOT NULL AND ({present}))")
        if required:
            checks.append(f"{reason} IS NOT NULL OR ({present})")
    elif required and (geometry or len(values) > 1 or nil_reason):
        checks.append(f"({present})")
    metadata = None
    if geometry:
        metadata = Column(name, geometry[1], comment, concept.title, alias=concept.alias)
    return Layout(columns, checks, geometry, metadata)


def create_table(
    db: sqlite3.Connection,
    table: str,
    summary: str,
    columns: list[Column],
    checks: list[str],
    geometry: tuple[str, str] | None = None,
    parent: str | None = None,
    maximum: int | None = None,
    geometry_metadata: Column | None = None,
    display_name: str = "",
) -> None:
    quoted = identifier(table)
    definitions = ["fid INTEGER PRIMARY KEY AUTOINCREMENT"]
    names = ["fid"]
    if parent:
        definitions.append(f"owner_id INTEGER NOT NULL REFERENCES {identifier(parent)}(fid) "
                           "ON DELETE CASCADE")
        names.append("owner_id")
    if geometry:
        names.append(geometry[0])
        definitions.append(f"{identifier(geometry[0])} {geometry[1]}")
    editable_names = [*names, *(column.name for column in columns), "createdBy", "updatedBy"]
    columns = [*columns, *AUDIT_COLUMNS]
    names.extend(column.name for column in columns)
    if len({name.lower() for name in names}) != len(names):
        raise ModelError(f"{table}: duplicate generated column name")
    definitions.extend(column.definition() for column in columns)
    definitions.extend(f"CHECK ({check})" for check in checks)
    db.execute(f"CREATE TABLE {quoted} ({', '.join(definitions)})")
    # QGIS may send explicit NULL timestamps, which bypass SQLite column defaults.
    insert_trigger = identifier(f"{table}__audit_insert")
    db.execute(
        f"CREATE TRIGGER {insert_trigger} AFTER INSERT ON {quoted}"
        " WHEN NEW.createdAt IS NULL OR NEW.updatedAt IS NULL"
        f" BEGIN UPDATE {quoted} SET createdAt = coalesce(NEW.createdAt, {UTC_NOW}),"
        f" updatedAt = coalesce(NEW.updatedAt, {UTC_NOW}) WHERE fid = NEW.fid; END"
    )
    # Watching only data and author columns prevents the timestamp update from recursing.
    changed_columns = ", ".join(identifier(name) for name in editable_names)
    update_trigger = identifier(f"{table}__audit_update")
    db.execute(
        f"CREATE TRIGGER {update_trigger} AFTER UPDATE OF {changed_columns} ON {quoted}"
        f" BEGIN UPDATE {quoted} SET updatedAt = {UTC_NOW} WHERE fid = NEW.fid; END"
    )
    db.execute(
        "INSERT INTO gpkg_contents(table_name, data_type, identifier, description, srs_id)"
        " VALUES (?, ?, ?, ?, ?)",
        (table, "features" if geometry else "attributes", display_name or table, summary,
         4326 if geometry else None),
    )
    if geometry:
        db.execute(
            "INSERT INTO gpkg_geometry_columns VALUES (?, ?, ?, 4326, 2, 2)",
            (table, *geometry),
        )
    metadata = [ID_COLUMN, *columns]
    if parent:
        metadata.append(OWNER_COLUMN)
    if geometry_metadata:
        metadata.append(geometry_metadata)
    alias_counts = Counter(column.alias for column in metadata if column.alias)
    db.executemany(
        "INSERT INTO gpkg_data_columns"
        " (table_name, column_name, name, title, description, constraint_name)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        ((table, column.name, column.alias if alias_counts[column.alias] == 1 else None,
          column.title or None, column.description, column.domain)
         for column in metadata),
    )
    domain_checks = []
    for column in columns:
        if column.domain:
            value = f"NEW.{identifier(column.name)}"
            domain = literal(column.domain)
            message = literal(f"{table}.{column.name}: invalid value for {column.domain}")
            domain_checks.append(f"""
                SELECT RAISE(ABORT, {message})
                WHERE {value} IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM gpkg_data_column_constraints
                    WHERE constraint_name = {domain}
                    AND (
                        (constraint_type = 'enum' AND value = CAST({value} AS TEXT))
                        OR (constraint_type = 'range' AND (
                            {value} > min OR ({value} = min AND min_is_inclusive)
                        ) AND (
                            {value} < max OR ({value} = max AND max_is_inclusive)
                        ))
                    )
                );
            """)
    if parent:
        db.execute(f"CREATE INDEX {identifier(table + '__owner_idx')} ON {quoted}(owner_id)")
    for event in ("INSERT", "UPDATE"):
        statements = domain_checks.copy()
        if maximum is not None:
            skip_row = " AND fid <> OLD.fid" if event == "UPDATE" else ""
            message = literal(f"{table}: maximum {maximum} occurrences per owner")
            statements.append(f"""
                SELECT RAISE(ABORT, {message}) WHERE (
                    SELECT count(*) FROM {quoted} WHERE owner_id = NEW.owner_id{skip_row}
                ) >= {maximum};
            """)
        if statements:
            trigger = identifier(f"{table}__validate_{event.lower()}")
            db.execute(f"CREATE TRIGGER {trigger} BEFORE {event} ON {quoted}"
                       f" BEGIN {' '.join(statements)} END")


ASSOCIATION_TABLE = "dgif_associations"
ASSOCIATION_FIELDS = (
    "start_class", "end_class", "association_name", "start_role", "start_multiplicity",
    "start_code", "start_description", "end_role", "end_multiplicity", "end_code",
    "end_description",
)


def create_association_catalog(db: sqlite3.Connection, directory: Path, emit_table) -> None:
    source = directory / "Associations.csv"
    if not source.exists():
        return
    rows = read_csv(source, *ASSOCIATION_COLUMNS)
    columns = ASSOCIATION_FIELDS
    table = ASSOCIATION_TABLE
    emit_table(table, "DGIF UML association definitions from Associations.csv.",
                 [Column(name, "TEXT", original) for name, original in
                  zip(columns, ASSOCIATION_COLUMNS, strict=True)], [])
    placeholders = ", ".join("?" for _ in columns)
    db.executemany(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",
        (tuple(row[key] or None for key in ASSOCIATION_COLUMNS) for row in rows),
    )


def build_geopackage(
    db: sqlite3.Connection, directory: Path, default_geometry: str, geometry_map: Path | None,
    dictionaries: dict[str, Dictionary],
    *,
    table_observer=None,
) -> tuple[int, int, int]:
    def emit_table(*args, **kwargs) -> None:
        create_table(db, *args, **kwargs)
        if table_observer is not None:
            table_observer(*args, **kwargs)

    classes = load_classes(directory, dictionaries.get("feature"))
    attributes = inherited_attributes(classes)
    concepts = load_concepts(dictionaries.get("attribute"))
    concept_name_counts = Counter(name for name, _ in concepts)
    concepts_by_name = {
        name: Concept(concept.title, concept.description, alias=concept.alias)
        for (name, _), concept in concepts.items() if concept_name_counts[name] == 1
    }
    enumerations = load_enumerations(directory, dictionaries.get("attribute_value"))
    reserved_names = set(classes) | {ASSOCIATION_TABLE}
    reserved_names.update(f"{name}__{attr.name}" for name, fields in attributes.items()
                          for attr in fields.values() if attr.maximum != 1)
    display_names = Counter(cls.display_name for cls in classes.values() if cls.display_name)
    geometry_types = {}
    if geometry_map:
        for row in read_csv(geometry_map, "class", "geometry_type"):
            name, kind = row["class"], row["geometry_type"].upper()
            if name not in classes or not classes[name].feature:
                raise ModelError(f"{geometry_map.name}: {name!r} is not a FeatureType")
            if name in geometry_types or kind not in GEOMETRY_TYPES:
                raise ModelError(f"{geometry_map.name}: duplicate class or invalid geometry for {name}")
            geometry_types[name] = kind

    if len({name.lower() for name in enumerations}) != len(enumerations):
        raise ModelError("Enumerations.csv: names collide when converted to lowercase")
    if {name.lower() for name in enumerations} & {name.lower() for name in RANGES}:
        raise ModelError("Enumerations.csv: enumeration name collides with a numeric domain")

    db.executescript(CORE_SQL)
    with db:
        db.executemany("INSERT INTO gpkg_spatial_ref_sys VALUES (?, ?, ?, ?, ?, ?)", [
            ("Undefined Cartesian", -1, "NONE", -1, "undefined", "Undefined Cartesian CRS"),
            ("Undefined geographic", 0, "NONE", 0, "undefined", "Undefined geographic CRS"),
            ("WGS 84", 4326, "EPSG", 4326, WGS84, "WGS 84 longitude/latitude"),
        ])
        db.executemany(
            "INSERT INTO gpkg_data_column_constraints"
            " (constraint_name, constraint_type, value, description) VALUES (?, 'enum', ?, ?)",
            ((name.lower(), code, entry.label) for name, values in enumerations.items()
             for code, entry in values.items()),
        )
        # The GeoPackage constraint description is the label shown by QGIS.
        db.execute("""
            CREATE TABLE dgif_domain_descriptions (
                domain_name TEXT NOT NULL,
                value TEXT NOT NULL,
                description TEXT NOT NULL,
                PRIMARY KEY (domain_name, value)
            )
        """)
        db.executemany(
            "INSERT INTO dgif_domain_descriptions VALUES (?, ?, ?)",
            ((name.lower(), code, entry.description) for name, values in enumerations.items()
             for code, entry in values.items() if entry.description),
        )
        repeated_count = 0
        used_ranges = set()
        for name, cls in classes.items():
            override = geometry_types.get(name, default_geometry) if cls.feature else None
            columns = []
            checks = []
            geometry = None
            geometry_metadata = None
            children = []
            for attr in attributes[name].values():
                concept = concepts.get((attr.name, attr.code)) or concepts_by_name.get(attr.name, Concept())
                repeated = attr.maximum != 1
                layout = attribute_layout(attr, concept, enumerations, override,
                                          repeated=repeated)
                used_ranges.update(column.domain for column in layout.columns
                                   if column.domain)
                if repeated:
                    children.append((attr, layout))
                    continue
                columns.extend(layout.columns)
                checks.extend(layout.checks)
                if layout.geometry:
                    if geometry:
                        raise ModelError(f"{name}: multiple single-valued geometry attributes")
                    geometry = layout.geometry
                    geometry_metadata = layout.geometry_metadata
            if cls.feature and geometry is None:
                geometry = "geometry", override
                geometry_metadata = Column("geometry", override, "Spatial geometry of the feature.")
            title = cls.display_name
            display_name = title if display_names[title] == 1 and title not in reserved_names else ""
            summary = "\n\n".join(filter(None, (cls.description, "" if display_name else cls.title,
                f"DGIF 531 code: {cls.code}" if cls.code else "",
                f"Inherits from: {', '.join(cls.parents)}" if cls.parents else "")))
            emit_table(name, summary, columns, checks, geometry,
                         geometry_metadata=geometry_metadata, display_name=display_name)
            for attr, layout in children:
                child = f"{name}__{attr.name}"
                maximum = "*" if attr.maximum is None else attr.maximum
                summary = f"{name}.{attr.name} · {attr.datatype} · {attr.minimum}..{maximum}"
                emit_table(child, summary, layout.columns, layout.checks, layout.geometry,
                             parent=name, maximum=attr.maximum,
                             geometry_metadata=layout.geometry_metadata)
                repeated_count += 1

        range_count = 0
        for name, (low, high) in RANGES.items():
            if name.lower() in used_ranges:
                db.execute(
                    "INSERT INTO gpkg_data_column_constraints"
                    " (constraint_name, constraint_type, min, min_is_inclusive,"
                    " max, max_is_inclusive, description) VALUES (?, 'range', ?, 1, ?, 1, ?)",
                    (name.lower(), low, high, f"DGIF {name}"),
                )
                range_count += 1
        create_association_catalog(db, directory, emit_table)
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ModelError("Generated GeoPackage contains invalid foreign keys")
    return len(classes), repeated_count, len(enumerations) + range_count
