"""Count the answer a second time, straight from the CSV files, sharing no code with the pipeline.

    python tests/independent_count.py "path/to/csv folder"

It uses only Python's own csv reader, no database, no made-up IDs and no moved dates. It repairs nothing:
a row with a problem is skipped. So it is a check on the supplied data, not a second pipeline.
"""

from __future__ import annotations

import csv
import sys
from collections.abc import Iterator
from datetime import date
from pathlib import Path


def rows(folder: Path, name: str) -> Iterator[dict[str, str]]:
    with (folder / f"{name}.csv").open(encoding="utf-8", newline="") as file:
        yield from csv.DictReader(file)


def day(text: str) -> date | None:
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def is_adult(born: date, on: date) -> bool:
    return (on.year - born.year, on.month, on.day) >= (18, born.month, born.day)


def count(folder: Path) -> int:
    born = {row["Id"]: day(row["BIRTHDATE"]) for row in rows(folder, "patients")}
    diabetic = {row["PATIENT"] for row in rows(folder, "conditions") if row["CODE"] == "44054006" and day(row["START"])}

    first_metformin: dict[str, date] = {}
    for row in rows(folder, "medications"):
        start = day(row["START"])
        if start and "metformin" in row["DESCRIPTION"].lower():
            first_metformin[row["PATIENT"]] = min(start, first_metformin.get(row["PATIENT"], start))

    high_afterwards = set()
    for row in rows(folder, "observations"):
        if row["CODE"] == "4548-4" and row["UNITS"] == "%" and row["PATIENT"] in first_metformin:
            taken = day(row["DATE"])
            if taken and taken > first_metformin[row["PATIENT"]] and float(row["VALUE"]) > 5.7:
                high_afterwards.add(row["PATIENT"])

    adults = {who for who, start in first_metformin.items() if (birth := born.get(who)) and is_adult(birth, start)}
    return len(diabetic & adults & high_afterwards)


if __name__ == "__main__":
    answer = count(Path(sys.argv[1]))
    print(f"{answer} patients" if answer >= 10 else "Fewer than 10 patients")
