import csv
from pathlib import Path
import sys

from .model import Dictionary, ModelError, UKRAINIAN_COLUMNS


DICTIONARY_FLAGS = {
    "feature": "--feature-dictionary",
    "attribute": "--attribute-dictionary",
    "attribute_value": "--attribute-value-concept-dictionary",
}
DICTIONARY_STEMS = {
    "feature": "featuredictionar",
    "attribute": "attributedictionary",
    "attribute_value": "attributevalueconceptdictionary",
}


def translation_columns(path: Path) -> tuple[str, ...]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        header = next(csv.reader(stream, strict=True), ())
    return tuple(column for column in UKRAINIAN_COLUMNS if column in header)


def select_dictionaries(
    directory: Path, overrides: dict[str, Path], *, translations: bool, interactive: bool,
) -> dict[str, Dictionary]:
    selected = {}
    files = sorted(
        (path for path in directory.iterdir() if path.is_file() and path.suffix.lower() == ".csv"),
        key=lambda path: (path.name.casefold(), path.name),
    )
    for key, stem in DICTIONARY_STEMS.items():
        flag = DICTIONARY_FLAGS[key]
        override = overrides.get(key)
        if override is not None:
            path = directory / override if override.parent == Path(".") else override
            selected[key] = Dictionary(path, translations)
            continue
        candidates = [path for path in files if stem in path.stem.casefold()]
        if not candidates:
            continue
        if len(candidates) == 1:
            selected[key] = Dictionary(candidates[0], translations)
            continue
        if not interactive:
            choices = ", ".join(path.name for path in candidates)
            raise ModelError(f"Знайдено кілька словників ({choices}). Укажіть один через {flag}.")
        headers = {path: translation_columns(path) for path in candidates}
        print(f"Виберіть словник ({flag}):", file=sys.stderr)
        for index, path in enumerate(candidates, 1):
            status = "є колонки перекладу" if headers[path] else "без колонок перекладу"
            print(f"  {index}. {path.name} ({status})", file=sys.stderr)
        while True:
            print(f"Номер файлу [1–{len(candidates)}]: ", end="", file=sys.stderr, flush=True)
            try:
                answer = input().strip()
            except EOFError as error:
                raise ModelError(f"Вибір перервано. Укажіть файл через {flag}.") from error
            if answer.isdecimal() and len(answer) <= len(str(len(candidates))):
                index = int(answer)
                if 1 <= index <= len(candidates):
                    path = candidates[index - 1]
                    break
        use_translations = translations and bool(headers[path])
        if use_translations:
            print(f"Знайдено {', '.join(headers[path])}.", file=sys.stderr)
            while True:
                print("Використати українські переклади? [Т/н]: ",
                      end="", file=sys.stderr, flush=True)
                try:
                    answer = input().strip().casefold()
                except EOFError as error:
                    raise ModelError("Підтвердьте вибір або вкажіть файл через " + flag) from error
                if answer in {"", "т", "так", "y", "yes", "н", "ні", "n", "no"}:
                    use_translations = answer in {"", "т", "так", "y", "yes"}
                    break
        selected[key] = Dictionary(path, use_translations)
    return selected
