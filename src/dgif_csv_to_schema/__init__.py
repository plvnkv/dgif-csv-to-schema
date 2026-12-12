import argparse
from contextlib import closing
import csv
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

from .dictionaries import DICTIONARY_FLAGS, select_dictionaries
from .geopackage import GEOMETRY_TYPES, build_geopackage
from .json_schema import write_json_schema
from .model import ModelError
from .postgresql import PostgreSQLSchema


def generate(
    source: Path, output: Path, default_geometry: str, geometry_map: Path | None,
    output_format: str | None = None,
    *, dictionary_overrides: dict[str, Path] | None = None, translations: bool = True,
    interactive: bool = False,
) -> tuple[int, int, int]:
    extension = output.suffix.lower().removeprefix(".")
    if extension not in {"gpkg", "json", "sql"}:
        raise ModelError("The output path must end in .gpkg, .json or .sql")
    if output_format is not None and extension != output_format:
        raise ModelError(f"--format {output_format} requires an output path ending in .{output_format}")
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    dictionaries = select_dictionaries(source, dictionary_overrides or {},
                                       translations=translations, interactive=interactive)
    with tempfile.NamedTemporaryFile(
        dir=output.parent, prefix=f".{output.stem}-", suffix=output.suffix, delete=False
    ) as temporary:
        staging = Path(temporary.name)
    try:
        database = staging if extension == "gpkg" else ":memory:"
        with closing(sqlite3.connect(database)) as db:
            postgres = PostgreSQLSchema() if extension == "sql" else None
            stats = build_geopackage(db, source, default_geometry, geometry_map, dictionaries,
                                     table_observer=postgres.add_table if postgres else None)
            if extension == "json":
                write_json_schema(db, staging)
            if postgres:
                postgres.write(db, staging)
        # Publish atomically without replacing a file created by a concurrent run.
        if os.name == "nt":
            staging.rename(output)
        else:
            output.hardlink_to(staging)
        return stats
    finally:
        staging.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate a GeoPackage, JSON schema or PostgreSQL/PostGIS SQL from DGIF CSV."
    )
    parser.add_argument("csv_directory", type=Path, help="directory with DGIF CSV files")
    parser.add_argument("output", type=Path, help="path to a new .gpkg, .json or .sql file")
    parser.add_argument("--format", choices=("gpkg", "json", "sql"),
                        help="output format (defaults to the output file extension)")
    parser.add_argument("--default-geometry", type=str.upper, choices=GEOMETRY_TYPES,
                        default="GEOMETRY", help="default FeatureType geometry (default: GEOMETRY)")
    parser.add_argument("--geometry-map", type=Path,
                        help="CSV with class,geometry_type columns for FeatureType overrides")
    for key, flag in DICTIONARY_FLAGS.items():
        parser.add_argument(flag, dest=key, type=Path, metavar="CSV",
                            help="select this dictionary instead of prompting")
    parser.add_argument("--no-translations", action="store_true",
                        help="use the original dictionary text")
    args = parser.parse_args(argv)
    try:
        classes, children, domains = generate(
            args.csv_directory, args.output, args.default_geometry, args.geometry_map, args.format,
            dictionary_overrides={key: getattr(args, key) for key in DICTIONARY_FLAGS
                                  if getattr(args, key) is not None},
            translations=not args.no_translations, interactive=True,
        )
    except (OSError, UnicodeError, csv.Error, ModelError, sqlite3.Error) as error:
        print(f"{parser.prog}: {error}", file=sys.stderr)
        return 1
    print(f"{args.output}: {classes} classes, {children} repeated-attribute tables, "
          f"{domains} domains")
    return 0
