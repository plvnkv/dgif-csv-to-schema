# DGIF CSV → GeoPackage, JSON or PostgreSQL SQL

This command-line tool generates a GeoPackage with empty DGIF layers and tables, a JSON description of the same schema, or SQL for PostgreSQL 19 and PostGIS 3.7. It requires Python 3.12 or later and uses the Python standard library. Open the GeoPackage in QGIS 4 to add data.

## Usage

Run this command from the `dgif-csv-to-schema` directory.

```powershell
uv run dgif-csv-to-schema ../2026-2/DGIF_2026-2_csv ./DGIF_2026-2.gpkg
```

To export the schema description as JSON, run the following command.

```powershell
uv run dgif-csv-to-schema ../2026-2/DGIF_2026-2_csv ./DGIF_2026-2.json --format json
```

The `--format` option accepts `gpkg`, `json`, or `sql`. If omitted, the tool determines the format from the output file extension. Geometry options apply to all three formats.

To run the tool in PowerShell without `uv`, use these commands.

```powershell
$env:PYTHONPATH = 'src'
python -m dgif_csv_to_schema ../2026-2/DGIF_2026-2_csv ./DGIF_2026-2.gpkg
```

The output directory must already exist. Choose a new file name. The tool leaves existing files untouched.

## PostgreSQL and PostGIS

Generate SQL and apply it to a PostgreSQL database. The example uses a new database named `dgif_2026_2`.

```powershell
uv run dgif-csv-to-schema ../2026-2/DGIF_2026-2_csv ./DGIF_2026-2.sql --format sql
createdb --encoding=UTF8 dgif_2026_2
psql -X -v ON_ERROR_STOP=1 -d dgif_2026_2 -f ./DGIF_2026-2.sql
```

Install PostGIS 3.7 on the PostgreSQL 19 server before applying the SQL. The script enables the extension if needed and creates a new `dgif` schema in one transaction. Use a database role that can create the schema and, if needed, enable PostGIS. [PostGIS 3.7 release notes](https://postgis.net/2026/10/PostGIS-3.7.0/)

An import of the full release creates thousands of objects in that transaction. If PostgreSQL reports `out of shared memory` with a `max_locks_per_transaction` hint, have the database administrator raise that server setting before retrying. [PostgreSQL lock configuration](https://www.postgresql.org/docs/19/runtime-config-locks.html)

- Spatial columns use PostGIS geometry with SRID 4326, GiST indexes, and geometry type checks. They accept optional Z and M coordinates.
- PostgreSQL domains enforce allowed codes and numeric ranges. In `dgif.dgif_domain_values`, `label` holds the short display name, and `description` holds the optional description from the dictionary. Table and column comments carry their descriptions and any selected translations.
- Repeated attributes use foreign keys. When a maximum cardinality is defined, a trigger assigns a slot and a unique constraint enforces the limit across concurrent writes. `dgif_occurrence_slot` is managed by the database. A conflicting concurrent write can be retried.
- Audit triggers populate timestamps and default the author fields to the database role. Timestamps use `timestamptz` and display in the session time zone.
- SQL identifiers preserve the source spelling and case. Geometry column names use lowercase letters, digits, and underscores so the PostGIS `geometry_columns` view can read their type and SRID from the constraints. Names longer than PostgreSQL's 63-byte limit are shortened with a stable hash suffix. [PostgreSQL identifier rules](https://www.postgresql.org/docs/19/sql-syntax-lexical.html)

If an older export has already been imported, run the following SQL to move descriptions that the older export appended to labels. Feature data and domain codes are unaffected. Descriptions absent from the original import require a fresh export from the CSV dictionaries.

```sql
BEGIN;
ALTER TABLE dgif.dgif_domain_values ADD COLUMN IF NOT EXISTS description text;
UPDATE dgif.dgif_domain_values
SET description = coalesce(description, substr(label, strpos(label, E'\n\n') + 2)),
    label = left(label, strpos(label, E'\n\n') - 1)
WHERE strpos(label, E'\n\n') > 0;
COMMIT;
```

## Dictionary selection and translations

The tool searches the input CSV directory for file names containing `FeatureDictionar`, `AttributeDictionary`, or `AttributeValueConceptDictionary`. If it finds multiple files for a dictionary, select one by number. The menu identifies files with translation columns. If you select one of these files, confirm whether to use the Ukrainian text. If the tool finds only one file for a dictionary, it uses that file and any available translations automatically.

To skip the prompts, specify the dictionary files explicitly. The tool looks for bare file names in the input CSV directory.

```powershell
uv run dgif-csv-to-schema ../2026-2/DGIF_2026-2_csv ./DGIF_2026-2.gpkg --feature-dictionary FeatureDictionaryUkr.csv
```

The `--attribute-dictionary` and `--attribute-value-concept-dictionary` options work the same way. Use `--no-translations` to use the original text from the selected files.

The tool supports the `Full Name Ukr`, `Definition Ukr`, and `Description Ukr` columns. Display names follow the format “Зона доступу (Access Zone)”. In descriptions, the Ukrainian text comes first, followed by a blank line and the original text. When a translation cell is empty, the original text remains available. Technical layer and field names, 531 codes, and stored values retain their source values.

The QGIS Browser shows technical layer names. The bilingual class name is available in the layer metadata, and the attribute table and form show bilingual field names as aliases. GeoPackage keeps coded-value descriptions in the separate `dgif_domain_descriptions` metadata table and uses short labels for the field domains. JSON stores coded-value descriptions in `description` when available. In JSON, `name` holds the technical layer name, `display_name` holds the display name, and `alias` holds the field alias.

## JSON structure

- `schema_version` identifies the version of the JSON structure, and `geopackage_user_version` identifies the version of the GeoPackage format it describes.
- `tables` lists tables and layers with columns in GeoPackage order, field types, defaults, domain references, and foreign keys. `create_sql` contains the exact table definition and `CHECK` constraints. `indexes_and_triggers` contains indexes and triggers, including domain validation rules and audit timestamp updates.
- `domains` contains coded values with their labels and numeric bounds with flags that indicate whether each bound is inclusive. `spatial_reference_systems` describes coordinate reference systems, and `associations` lists UML associations from the CSV.

## Geometry and editing in QGIS

The file uses WGS 84 (EPSG:4326). The CSV files do not specify a concrete geometry type for each FeatureType, so FeatureType layers use `GEOMETRY` by default. To digitize from an empty template, specify concrete geometry types for the layers you need in a `geometries.csv` file.

```csv
class,geometry_type
AcousticStation,POINT
AccessZone,POLYGON
```

```powershell
uv run dgif-csv-to-schema ../2026-2/DGIF_2026-2_csv ./DGIF_2026-2.gpkg --geometry-map ./geometries.csv
```

Use `--default-geometry` to set a common geometry type for FeatureTypes missing from the mapping file. Supported types are `GEOMETRY`, `POINT`, `MULTIPOINT`, `LINESTRING`, `MULTILINESTRING`, `POLYGON`, `MULTIPOLYGON`, and `GEOMETRYCOLLECTION`. Type layers with spatial attributes use the geometry type derived from their DGIM declaration.

In QGIS, open the GeoPackage from the Browser panel, add the layers you need, and enable editing. QGIS uses dropdown lists for coded-value fields and the Range widget for numeric domains. To enter fractional values in the Range widget, set the number of decimal places in the layer's attribute form settings. The GeoPackage stores fractional bounds and values. To save a record, supply the required attributes, including the inherited `uniqueUniversalEntityIdentifier` and `beginLifespanVersion`, or fill in the corresponding `__nilReason` fields when a value is unavailable.

## Schema contents

- `FeatureType.csv` and `Type.csv` define classes and attributes. Derived classes inherit fields from their ancestors. Class and attribute names come from the CSV files. Descriptions come from the corresponding dictionaries.
- Attribute descriptions use the exact name and 531 code when available, with a fallback to an unambiguous name match. If a description cannot be matched, the field still carries its DGIF code, type, and cardinality. Generated subfields retain the source attribute description and add their specific purpose. PostgreSQL exposes these descriptions as column comments, and GeoPackage and JSON store them as field metadata.
- `Enumerations.csv` defines domains. Fields store 531 codes as text to preserve their original formatting. Enumerations without a complete set of unique codes use literal names. The tool removes identical duplicates.
- `AttributeDictionary.csv` defines specialized numeric types. Shared ranges are stored as native GeoPackage domains. The `__lower`, `__upper`, and `__closure` fields represent intervals. Measurements also have a `__unit` field. Reasons for missing values, interval closure types, and geodetic datums use shared domains.
- Repeating attributes are stored in a `Class__attribute` table. Save the parent record first, then add one row per value and set `owner_id` to the parent's `fid`. Foreign keys maintain the relationship, and finite maximum cardinalities are enforced on write. The table description specifies the minimum number of child rows. Check that minimum when validating data completeness.
- `dgif_associations` is a reference catalog of UML association definitions from `Associations.csv`. Relationships between individual records can be configured in the QGIS project to match the working model.
- Composite ISO `CI_*` values are stored as JSON in text fields. The schema provides text fields for `GM_Solid` and `GM_MultiSolid`. The internal structure of these types and the OCL rules fall outside the schema that can be reconstructed from these CSV files.

The required files are `FeatureType.csv`, `Type.csv`, and `Enumerations.csv`. The standard 2026-2 export also includes dictionaries and `Associations.csv`. These files add descriptions, specialized constraints, and the association catalog. Data tables are created empty, and the association catalog is populated with descriptions from the CSV.

## Audit fields

Every DGIF layer and table ends with `createdAt`, `updatedAt`, `createdBy`, and `updatedBy`. The GeoPackage automatically records creation and last-modified timestamps in UTC. Fill in `createdBy` when adding a record and `updatedBy` when editing it.

To populate names automatically in QGIS, set the default expression for both fields to `@user_full_name` in the layer's attribute form settings. For `updatedBy`, enable **Apply default value on update**. [QGIS documentation on field defaults](https://docs.qgis.org/4.4/en/docs/user_manual/working_with_vector/vector_properties.html#default-values)

## Verification

From the project directory, run `uv run python -m unittest discover -s tests -v`. The tests use the 2026-2 release CSV files from the adjacent directory.
