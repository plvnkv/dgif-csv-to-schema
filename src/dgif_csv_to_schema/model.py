import csv
from dataclasses import dataclass, field
from pathlib import Path


class ModelError(ValueError):
    """The CSV files do not describe a supported DGIF schema."""


UKRAINIAN_COLUMNS = ("Full Name Ukr", "Definition Ukr", "Description Ukr")


@dataclass(frozen=True)
class Dictionary:
    path: Path
    translate: bool

    def rows(self, *required: str) -> list[dict[str, str]]:
        rows = read_csv(self.path, *required)
        if not self.translate:
            for row in rows:
                for column in UKRAINIAN_COLUMNS:
                    row.pop(column, None)
        return rows


def read_csv(path: Path, *required: str, optional: bool = False) -> list[dict[str, str]]:
    if optional and not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        missing = set(required).difference(reader.fieldnames or ())
        if missing:
            raise ModelError(f"{path.name}: missing columns {', '.join(sorted(missing))}")
        rows = []
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ModelError(f"{path.name}:{reader.line_num}: wrong number of columns")
            rows.append({key: value.strip() for key, value in row.items()})
        return rows


@dataclass(frozen=True)
class Attribute:
    name: str
    code: str
    datatype: str
    minimum: int
    maximum: int | None


@dataclass
class Class:
    name: str
    feature: bool
    code: str
    title: str
    description: str
    parents: tuple[str, ...]
    display_name: str = ""
    declared: dict[str, Attribute] = field(default_factory=dict)


@dataclass(frozen=True)
class Concept:
    title: str = ""
    description: str = ""
    datatype: str = ""
    alias: str = ""


def description(row: dict[str, str]) -> str:
    return "\n\n".join(filter(None, (row.get("Definition"), row.get("Description"))))


def translated_description(row: dict[str, str]) -> str:
    ukrainian = "\n\n".join(filter(None, (row.get("Definition Ukr"), row.get("Description Ukr"))))
    if not ukrainian:
        return ""
    return "\n\n".join(filter(None, (ukrainian, description(row))))


def translated_title(row: dict[str, str], fallback: str) -> str:
    ukrainian = row.get("Full Name Ukr")
    original = row["Full Name"] or fallback
    return f"{ukrainian} ({original})" if ukrainian else ""


CLASS_COLUMNS = (
    "531Code", "Definition", "Description", "Inherits from", "AttributeName",
    "Attribute 531Code", "Minimum multiplicity", "Maximum multiplicity", "Data Type",
)
ASSOCIATION_COLUMNS = (
    "FeatureType/Type Name 1", "FeatureType/Type Name 2", "Association Name",
    "Association Start Name", "Initial multiplicity", "Association Start 531 Code",
    "Association Start Description", "Association End Name", "Final multiplicity",
    "Association End 531 Code", "Association End Description",
)


def load_classes(directory: Path, dictionary: Dictionary | None) -> dict[str, Class]:
    concepts = {row["Name"]: row for row in dictionary.rows("Name", "Full Name")} if dictionary else {}
    classes = {}
    for filename, feature in (("FeatureType", True), ("Type", False)):
        name_column = f"{filename} Name"
        for row in read_csv(directory / f"{filename}.csv", name_column, *CLASS_COLUMNS):
            name = row[name_column]
            if not name:
                raise ModelError(f"{filename}.csv: empty class name")
            parents = tuple(part.strip() for part in row["Inherits from"].split(",") if part.strip())
            if name not in classes:
                concept = concepts.get(name)
                title = translated_title(concept, name) if concept else ""
                texts = dict(concept or row)
                for field in ("Definition", "Description"):
                    texts[field] = texts.get(field) or row[field]
                classes[name] = Class(name, feature, row["531Code"],
                                      title or (concept["Full Name"] if concept else ""),
                                      translated_description(texts) or description(texts),
                                      parents, display_name=title)
            cls = classes[name]
            if (cls.feature, cls.code, cls.parents) != (feature, row["531Code"], parents):
                raise ModelError(f"{name}: inconsistent class rows")
            if attribute := row["AttributeName"]:
                datatype = row["Data Type"]
                try:
                    minimum = int(row["Minimum multiplicity"])
                    upper = row["Maximum multiplicity"]
                    maximum = None if upper == "*" else int(upper)
                except ValueError as error:
                    raise ModelError(f"{name}.{attribute}: invalid multiplicity") from error
                if minimum < 0 or (maximum is not None and maximum < max(1, minimum)):
                    raise ModelError(f"{name}.{attribute}: invalid multiplicity {minimum}..{upper}")
                if not datatype or attribute in cls.declared:
                    raise ModelError(f"{name}.{attribute}: missing datatype or duplicate attribute")
                cls.declared[attribute] = Attribute(
                    attribute, row["Attribute 531Code"], datatype, minimum, maximum,
                )
    if not classes:
        raise ModelError("FeatureType.csv and Type.csv contain no classes")
    return classes


def inherited_attributes(classes: dict[str, Class]) -> dict[str, dict[str, Attribute]]:
    resolved = {}
    active = set()

    def resolve(name: str) -> dict[str, Attribute]:
        if name in resolved:
            return resolved[name]
        if name in active:
            raise ModelError(f"{name}: inheritance cycle")
        if name not in classes:
            raise ModelError(f"{name}: inherited class is missing")
        active.add(name)
        cls = classes[name]
        attributes = {}
        for parent in cls.parents:
            for key, attribute in resolve(parent).items():
                if key in attributes and attributes[key] != attribute and key not in cls.declared:
                    raise ModelError(f"{name}.{key}: conflicting inherited definitions")
                attributes[key] = attribute
        attributes.update(cls.declared)
        active.remove(name)
        resolved[name] = attributes
        return attributes

    for name in classes:
        resolve(name)
    return resolved


def load_concepts(dictionary: Dictionary | None) -> dict[tuple[str, str], Concept]:
    if dictionary is None:
        return {}
    concepts = {}
    for row in dictionary.rows("Name", "Full Name", "531Code", "attributeDatatype"):
        key = row["Name"], row["531Code"]
        alias = translated_title(row, row["Name"])
        concept = Concept(alias or row["Full Name"], translated_description(row) or description(row),
                          row["attributeDatatype"], alias)
        if key in concepts and concepts[key].datatype != concept.datatype:
            # The declared DGIM datatype still provides the field representation.
            concept = Concept(concept.title, concept.description, alias=concept.alias)
        concepts[key] = concept
    return concepts


@dataclass(frozen=True)
class DomainValue:
    label: str
    description: str = ""


def load_enumerations(
    directory: Path, dictionary: Dictionary | None,
) -> dict[str, dict[str, DomainValue]]:
    concepts = {}
    if dictionary:
        for row in dictionary.rows("attributeValueConceptList", "attributeValueConcept", "Full Name"):
            literal = row["attributeValueConcept"]
            title = translated_title(row, literal) or row["Full Name"] or literal
            concepts[row["attributeValueConceptList"], literal] = DomainValue(
                title, translated_description(row) or description(row),
            )
    literals: dict[str, dict[str, str]] = {}
    for row in read_csv(directory / "Enumerations.csv",
                        "Enumeration Name", "Enum", "Enum 531Code"):
        name, literal, code = row["Enumeration Name"], row["Enum"], row["Enum 531Code"]
        if not name or not literal:
            raise ModelError("Enumerations.csv: empty enumeration name or literal")
        values = literals.setdefault(name, {})
        if literal in values and values[literal] != code:
            raise ModelError(f"{name}.{literal}: inconsistent literal codes")
        values[literal] = code
    domains = {}
    for name, values in literals.items():
        # If codes are absent or ambiguous, use literal names for the entire domain.
        coded = all(values.values()) and len(set(values.values())) == len(values)
        concept_list = name.rsplit("_", 1)[-1]
        domains[name] = {
            (code if coded else literal): concepts.get((concept_list, literal), DomainValue(literal))
            for literal, code in values.items()
        }
    return domains
