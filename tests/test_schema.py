from contextlib import closing
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from dgif_csv_to_schema import main
from dgif_csv_to_schema.model import CLASS_COLUMNS


CSV_DIR = Path(__file__).resolve().parents[2] / "2026-2" / "DGIF_2026-2_csv"
ORIGINAL_DICTIONARIES = (
    "--feature-dictionary", "FeatureDictionary.csv",
    "--attribute-dictionary", "AttributeDictionary.csv",
    "--attribute-value-concept-dictionary", "AttributeValueConceptDictionary.csv",
)


class ReleaseSchemaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.output = Path(temp.name) / "release.gpkg"
        cls.mapping = Path(temp.name) / "geometry.csv"
        cls.mapping.write_text("class,geometry_type\nAcousticStation,POINT\n", encoding="utf-8")
        if main([str(CSV_DIR), str(cls.output), "--geometry-map", str(cls.mapping),
                 *ORIGINAL_DICTIONARIES]) != 0:
            raise AssertionError("The DGIF 2026-2 CLI generation failed")

    def test_catalogs_geometries_and_global_domains(self):
        with closing(sqlite3.connect(self.output)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("SELECT count(*) FROM gpkg_contents").fetchone(), (2233,))
            self.assertEqual(db.execute("SELECT count(*) FROM dgif_associations").fetchone(), (731,))
            geometry = dict(db.execute(
                "SELECT table_name, geometry_type_name FROM gpkg_geometry_columns"
            ))
            self.assertEqual(geometry["AcousticStation"], "POINT")
            self.assertEqual(geometry["AccessZone"], "GEOMETRY")
            self.assertEqual(geometry["PointGeometryInfo"], "POINT")
            self.assertNotIn("Entity", geometry)
            self.assertEqual(db.execute("""
                SELECT constraint_name FROM gpkg_data_columns
                WHERE table_name='AcousticStation'
                AND column_name='beginLifespanVersion__nilReason'
            """).fetchone(), ("valuenilreason",))
            self.assertEqual(db.execute("""
                SELECT count(*) FROM gpkg_data_column_constraints
                WHERE constraint_name='bridgepier_physicalcondition'
            """).fetchone(), (7,))
            self.assertEqual(db.execute("""
                SELECT value FROM gpkg_data_column_constraints
                WHERE constraint_name='verticaldatum' AND value='wgs84'
            """).fetchone(), ("wgs84",))

    def test_enforces_range_enum_and_repeated_attribute_limits(self):
        with closing(sqlite3.connect(self.output)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                insert = """
                    INSERT INTO LeadingLine(
                        uniqueUniversalEntityIdentifier, beginLifespanVersion, geometry__nilReason,
                        bearingOfObject__lower, bearingOfObject__upper, bearingOfObject__closure
                    ) VALUES ('test-line', '2026-01-01', '-999999', ?, ?, '5')
                """
                with self.assertRaisesRegex(sqlite3.IntegrityError, "realnonneg359r9"):
                    db.execute(insert, (0, 360))
                db.execute(insert, (0, 359.9))
                owner = db.execute("""
                    INSERT INTO FloatingDryDock(
                        uniqueUniversalEntityIdentifier, beginLifespanVersion, geometry__nilReason
                    ) VALUES ('test-dock', '2026-01-01', '-999999') RETURNING fid
                """).fetchone()[0]
                insert_material = """
                    INSERT INTO FloatingDryDock__structMatType(owner_id, structMatType)
                    VALUES (?, ?)
                """
                with self.assertRaisesRegex(sqlite3.IntegrityError, "floatingdrydock_structmattype"):
                    db.execute(insert_material, (owner, "unlisted"))
                with self.assertRaisesRegex(sqlite3.IntegrityError, "FOREIGN KEY"):
                    db.execute(insert_material, (owner + 1, "9"))
                db.executemany(insert_material, [(owner, "9"), (owner, "21")])
                with self.assertRaisesRegex(sqlite3.IntegrityError, "maximum 2"):
                    db.execute(insert_material, (owner, "64"))
                db.execute("DELETE FROM FloatingDryDock WHERE fid=?", (owner,))
                self.assertEqual(db.execute(
                    "SELECT count(*) FROM FloatingDryDock__structMatType"
                ).fetchone(), (0,))
                db.execute("DELETE FROM LeadingLine")

    def test_existing_file_is_preserved(self):
        original_size = self.output.stat().st_size
        self.assertEqual(main([str(CSV_DIR), str(self.output)]), 1)
        self.assertEqual(self.output.stat().st_size, original_size)

    def test_json_matches_geopackage_schema(self):
        output = self.output.with_suffix(".json")
        self.assertEqual(main([
            str(CSV_DIR), str(output), "--format", "json", "--geometry-map", str(self.mapping),
            *ORIGINAL_DICTIONARIES,
        ]), 0)
        schema = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(schema["schema_version"], 1)
        tables = {table["name"]: table for table in schema["tables"]}
        with closing(sqlite3.connect(self.output)) as db:
            physical_tables = dict(db.execute("""
                SELECT c.table_name, s.sql FROM gpkg_contents c
                JOIN sqlite_schema s ON s.name = c.table_name AND s.type = 'table'
            """))
            self.assertEqual(physical_tables, {name: table["create_sql"]
                                              for name, table in tables.items()})
            self.assertEqual(len(schema["domains"]), db.execute("""
                SELECT count(DISTINCT constraint_name) FROM gpkg_data_column_constraints
            """).fetchone()[0])
        self.assertEqual(len(schema["associations"]), 731)
        station = tables["AcousticStation"]
        self.assertEqual(station["geometry"]["geometry_type_name"], "POINT")
        self.assertEqual([field["name"] for field in station["columns"][-4:]],
                         ["createdAt", "updatedAt", "createdBy", "updatedBy"])
        self.assertIn("strftime", station["columns"][-4]["default_sql"])
        self.assertIn("AcousticStation__audit_update",
                      {item["name"] for item in station["indexes_and_triggers"]})
        material = tables["FloatingDryDock__structMatType"]
        self.assertEqual(material["foreign_keys"][0]["referenced_table"], "FloatingDryDock")
        materials = schema["domains"]["accesszone_structmattype"]["values"]
        self.assertEqual(next(entry["label"] for entry in materials if entry["value"] == "7"),
                         "Bedrock")
        self.assertEqual(schema["domains"]["realnonneg359r9"]["max"], 359.9)
        self.assertEqual(main([str(CSV_DIR), str(output), "--format", "gpkg"]), 1)
        self.assertEqual(main([str(CSV_DIR), str(output)]), 1)
        self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["schema_version"], 1)

    def test_audit_columns_and_timestamps(self):
        with closing(sqlite3.connect(self.output)) as db:
            for (table,) in db.execute("SELECT table_name FROM gpkg_contents"):
                columns = db.execute(
                    "SELECT name, type FROM pragma_table_info(?) ORDER BY cid", (table,)
                ).fetchall()
                self.assertEqual(columns[-4:], [
                    ("createdAt", "DATETIME"),
                    ("updatedAt", "DATETIME"),
                    ("createdBy", "TEXT"),
                    ("updatedBy", "TEXT"),
                ], table)

            db.execute("PRAGMA recursive_triggers=ON")
            fid, created, updated = db.execute("""
                INSERT INTO AcousticStation(
                    uniqueUniversalEntityIdentifier, beginLifespanVersion,
                    geometry__nilReason, createdBy
                ) VALUES ('audit-test', '2026-01-01', '-999999', 'creator')
                RETURNING fid, createdAt, updatedAt
            """).fetchone()
            self.assertEqual(created, updated)
            self.assertEqual(datetime.fromisoformat(created).tzinfo, timezone.utc)

            db.execute("UPDATE AcousticStation SET updatedAt='2000-01-01T00:00:00.000Z'"
                       " WHERE fid=?", (fid,))
            db.execute("UPDATE AcousticStation SET asisNumber=12, updatedBy='editor'"
                       " WHERE fid=?", (fid,))
            row = db.execute("SELECT createdAt, updatedAt, createdBy, updatedBy"
                             " FROM AcousticStation WHERE fid=?", (fid,)).fetchone()
            self.assertEqual((row[0], row[2], row[3]), (created, "creator", "editor"))
            self.assertGreaterEqual(row[1], created)

            fid = db.execute("""
                INSERT INTO AcousticStation(
                    uniqueUniversalEntityIdentifier, beginLifespanVersion,
                    geometry__nilReason, createdAt, updatedAt
                ) VALUES ('audit-qgis-test', '2026-01-01', '-999999', NULL, NULL)
                RETURNING fid
            """).fetchone()[0]
            created, updated = db.execute(
                "SELECT createdAt, updatedAt FROM AcousticStation WHERE fid=?", (fid,)
            ).fetchone()
            self.assertEqual(created, updated)
            self.assertEqual(datetime.fromisoformat(created).tzinfo, timezone.utc)


class LocalizedDictionariesTest(unittest.TestCase):
    def test_selection_and_bilingual_output(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)

            def write(name, header, *rows):
                with (source / f"{name}.csv").open("w", encoding="utf-8", newline="") as stream:
                    writer = csv.DictWriter(stream, fieldnames=header)
                    writer.writeheader()
                    writer.writerows(rows)

            write("FeatureType", ("FeatureType Name", *CLASS_COLUMNS), {
                "FeatureType Name": "Station", "AttributeName": "state", "Data Type": "Station_stateMeta",
                "Attribute 531Code": "STA", "Minimum multiplicity": "0", "Maximum multiplicity": "1",
                "Description": "Model description retained from FeatureType.",
            }, {
                "FeatureType Name": "Station", "AttributeName": "sensorPoint", "Data Type": "GM_Point",
                "Attribute 531Code": "SPT", "Minimum multiplicity": "0", "Maximum multiplicity": "*",
            }, {
                "FeatureType Name": "Station", "AttributeName": "depth", "Data Type": "MeasureIntervalMeta",
                "Attribute 531Code": "DPT", "Minimum multiplicity": "0", "Maximum multiplicity": "1",
            }, {
                "FeatureType Name": "MobileStation", "Inherits from": "Station",
            })
            write("Type", ("Type Name", *CLASS_COLUMNS))
            write("Enumerations", ("Enumeration Name", "Enum", "Enum 531Code"),
                  {"Enumeration Name": "Station_state", "Enum": "active", "Enum 531Code": "7"})
            translations = ("Full Name Ukr", "Definition Ukr", "Description Ukr")
            feature = {"Name": "Station", "Full Name": "Station", "Definition": "English definition.",
                       "Description": "English description."}
            write("FeatureDictionary", tuple(feature), feature)
            write("FeatureDictionaryUkr", (*feature, *translations),
                  {**feature, "Description": "", "Full Name Ukr": "Станція", "Definition Ukr": "Українське визначення.",
                   "Description Ukr": "Український опис."})
            write("AttributeDictionaryUkr", ("Name", "531Code", "attributeDatatype", "Full Name",
                  "Definition", *translations), {"Name": "state", "531Code": "ST0",
                   "attributeDatatype": "Enumeration", "Full Name": "State", "Full Name Ukr": "Стан",
                   "Definition": "Status of the station.", "Definition Ukr": "Поточний стан."},
                  {"Name": "sensorPoint", "531Code": "SPT", "Full Name": "Sensor point",
                   "Definition": "Location of an individual sensor."},
                  {"Name": "depth", "531Code": "DPT", "Full Name": "Depth",
                   "Definition": "Observed depth interval."})
            write("AttributeValueConceptDictionaryUkr",
                  ("attributeValueConceptList", "attributeValueConcept", "Full Name", "Definition",
                   *translations),
                  {"attributeValueConceptList": "state", "attributeValueConcept": "active",
                   "Full Name": "Active", "Full Name Ukr": "Активний",
                   "Definition": "Currently in use.", "Definition Ukr": "Зараз використовується."})

            gpkg = source / "schema.gpkg"
            with patch("builtins.input", side_effect=["3", "2", "так"]) as answer:
                self.assertEqual(main([str(source), str(gpkg)]), 0)
                self.assertEqual(answer.call_count, 3)
            with closing(sqlite3.connect(gpkg)) as db:
                title, summary = db.execute("""
                    SELECT identifier, description FROM gpkg_contents WHERE table_name='Station'
                """).fetchone()
                self.assertEqual(title, "Станція (Station)")
                self.assertTrue(summary.startswith("Українське визначення.\n\nУкраїнський опис.\n\n"
                                                   "English definition.\n\nModel description retained from FeatureType."))
                alias, comment = db.execute("""
                    SELECT name, description FROM gpkg_data_columns
                    WHERE table_name='Station' AND column_name='state'
                """).fetchone()
                self.assertEqual(alias, "Стан (State)")
                self.assertTrue(comment.startswith("Поточний стан.\n\nStatus of the station."))
                self.assertEqual(db.execute("""
                    SELECT value, description FROM gpkg_data_column_constraints
                    WHERE constraint_name='station_state'
                """).fetchone(), ("7", "Активний (Active)"))
                self.assertEqual(db.execute("""
                    SELECT description FROM dgif_domain_descriptions
                    WHERE domain_name='station_state' AND value='7'
                """).fetchone(), ("Зараз використовується.\n\nCurrently in use.",))

            output = source / "schema.json"
            selection = [str(source), str(output), "--feature-dictionary", "FeatureDictionaryUkr.csv"]
            with patch("builtins.input", side_effect=AssertionError("Unexpected prompt")):
                self.assertEqual(main(selection), 0)
            schema = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(schema["domains"]["station_state"]["values"], [{
                "value": "7", "label": "Активний (Active)",
                "description": "Зараз використовується.\n\nCurrently in use.",
            }])
            tables = {entry["name"]: entry for entry in schema["tables"]}
            table = tables["Station"]
            self.assertEqual((table["name"], table["display_name"]), ("Station", "Станція (Station)"))
            self.assertEqual(next(field["alias"] for field in table["columns"]
                                  if field["name"] == "state"), "Стан (State)")
            for table_name, field, text in [
                ("MobileStation", "state", "Status of the station."),
                ("Station", "depth__closure", "Observed depth interval."),
                ("MobileStation__sensorPoint", "sensorPoint", "Location of an individual sensor."),
                ("Station__sensorPoint", "owner_id", "Identifier (fid) of the parent record."),
            ]:
                column = next(c for c in tables[table_name]["columns"] if c["name"] == field)
                self.assertIn(text, column["description"])

            with patch("builtins.input", side_effect=["2", "ні"]):
                original = source / "original.json"
                self.assertEqual(main([str(source), str(original)]), 0)
            english = next(table for table in json.loads(original.read_text(encoding="utf-8"))["tables"]
                           if table["name"] == "Station")
            self.assertEqual(english["display_name"], "Station")
            self.assertIn("English definition.", english["description"])
            self.assertNotIn("Станція", english["description"])

            sql_output = source / "schema.sql"
            self.assertEqual(main([
                str(source), str(sql_output), "--format", "sql",
                "--feature-dictionary", "FeatureDictionaryUkr.csv", "--default-geometry", "POINT",
            ]), 0)
            ddl = sql_output.read_text(encoding="utf-8")
            self.assertIn('CREATE TABLE dgif."Station"', ddl)
            self.assertIn('GeometryType("geometry") = \'POINT\'::text', ddl)
            self.assertIn("CREATE DOMAIN dgif.\"domain_text_station_state\"", ddl)
            self.assertIn("INSERT INTO dgif.dgif_domain_values (domain_name, value, label, description)", ddl)
            self.assertIn("'station_state', '7', 'Активний (Active)', "
                          "'Зараз використовується.\n\nCurrently in use.'", ddl)
            self.assertIn('COMMENT ON COLUMN dgif."Station"."state" IS \'Стан (State)', ddl)
            self.assertIn('COMMENT ON COLUMN dgif."Station__sensorPoint"."sensorpoint" IS '
                          "'Sensor point\n\nLocation of an individual sensor.", ddl)
            self.assertIn('EXECUTE FUNCTION dgif.set_audit_fields()', ddl)
            self.assertTrue(ddl.endswith("COMMIT;\n"))


if __name__ == "__main__":
    unittest.main()
