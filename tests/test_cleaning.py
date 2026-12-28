"""Every rule, on one folder where each patient has one problem."""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any

import duckdb
import pytest
from conftest import Builder, Built

from clinical.config import COLUMNS, FILES, OWNER_ONLY, REJECT, REMOVE, RULES
from clinical.reading import InputError, load_folder
from clinical.reference import lab_rules, lab_units, read_drug_name
from clinical.sample import DIABETES, HEADERS, Folder

Lab = dict[str, str]

# name -> (columns of the lab row, expected rule in rejects.csv, expected rules in flags.csv, stored value and unit)
LABS: dict[str, tuple[Lab, str | None, list[str], tuple[Any, ...] | None]] = {
    "plain": ({}, None, [], (6.8, None, "%")),
    "text ten": ({"value": "10.2"}, None, [], (10.2, None, "%")),
    "mmol/mol": ({"value": "48", "unit": "mmol/mol"}, None, ["UNIT_CONVERTED"], (6.543, None, "%")),
    "48 percent": ({"value": "48"}, "IMPLAUSIBLE_VALUE", [], None),
    "20 percent": ({"value": "20"}, None, [], (20.0, None, "%")),
    "under 3": ({"value": "2.9"}, None, ["DOUBTFUL_VALUE"], (2.9, None, "%")),
    "letters": ({"value": "abc"}, "NOT_A_NUMBER", [], None),
    "not a number": ({"value": "NaN"}, "NOT_A_NUMBER", [], None),
    "infinity": ({"value": "inf"}, "NOT_A_NUMBER", [], None),
    "overflow": ({"value": "1e999"}, "NOT_A_NUMBER", [], None),
    "underscore": ({"value": "1_0"}, "NOT_A_NUMBER", [], None),
    "called text": ({"value": "high", "kind": "text"}, "NOT_A_NUMBER", [], None),
    "blank value": ({"value": " "}, "MISSING_VALUE", [], None),
    "blank unit": ({"unit": ""}, "MISSING_UNIT", [], None),
    "null unit": ({"unit": "null"}, "MISSING_UNIT", [], None),
    "wrong unit": ({"unit": "mg/dL"}, "WRONG_UNIT", [], None),
    "blank code": ({"code": ""}, "MISSING_CODE", [], None),
    "blank date": ({"date": ""}, "MISSING_DATE", [], None),
    "30 February": ({"date": "2019-02-30"}, "IMPOSSIBLE_DATE", [], None),
    "month 13": ({"date": "2019-13-01T00:00:00Z"}, "IMPOSSIBLE_DATE", [], None),
    "hour 25": ({"date": "2019-01-01T25:00:00Z"}, "IMPOSSIBLE_DATE", [], None),
    "day first": ({"date": "01/02/2019"}, "IMPOSSIBLE_DATE", [], None),
    "year 201": ({"date": "0201-01-01"}, "IMPOSSIBLE_DATE", [], None),
    "future": ({"date": "2024-07-01"}, "FUTURE_DATE", [], None),
    "last allowed day": ({"date": "2024-06-30"}, None, [], (6.8, None, "%")),
    "before birth": ({"date": "1960-06-14"}, "BEFORE_BIRTH", [], None),
    "globulin label": (
        {"code": "10834-0", "value": "2.8", "unit": "g/L"},
        None,
        ["UNIT_LABEL_CORRECTED"],
        (2.8, None, "g/dL"),
    ),
    "globulin": ({"code": "10834-0", "value": "2.8", "unit": "g/dL"}, None, [], (2.8, None, "g/dL")),
    "globulin per litre": ({"code": "10834-0", "value": "28", "unit": "g/L"}, None, ["UNIT_CONVERTED"], (2.8, None, "g/dL")),
    "protein label": ({"code": "2885-2", "value": "71", "unit": "g/dL"}, None, ["UNIT_LABEL_CORRECTED"], (7.1, None, "g/dL")),
    "renamed": ({"code": "1742-6", "value": "30", "unit": "[iU]/L"}, None, ["UNIT_RENAMED"], (30.0, None, "U/L")),
    "text result": (
        {"code": "72166-2", "value": "Never smoker", "unit": "", "kind": "text"},
        None,
        ["RARE_TEXT_REMOVED"],  # only two patients in this folder have it
        (None, "[removed]", None),
    ),
    "null as unit of a text": (
        {"code": "72166-2", "value": "Never smoker", "unit": "null", "kind": "text"},
        None,
        ["NULL_WORD_BLANKED", "RARE_TEXT_REMOVED"],
        (None, "[removed]", None),
    ),
    "embedded picture": (
        {"code": "scan", "value": "iVBORw0KGgo" + "A" * 300, "unit": "", "kind": "text"},
        None,
        ["LONG_TEXT_REMOVED"],
        (None, "[removed]", None),
    ),
}


@pytest.fixture(scope="module")
def people() -> dict[str, str]:
    return {}


@pytest.fixture(scope="module")
def messy(build: Builder, people: dict[str, str]) -> Built:
    folder = Folder()

    def person(name: str, birth: str = "1960-06-15", **more: str) -> str:
        people[name] = folder.patient(len(people) + 1, birth, **more)
        return people[name]

    for name, (lab, *_) in LABS.items():
        folder.lab(person(name), **lab)

    folder.lab(person("two answers"), value="6.1")
    folder.lab(people["two answers"], value="7.2")
    folder.lab(person("repeat"))
    folder.lab(people["repeat"])
    folder.lab(person("dead", DEATHDATE="2016-08-31"))
    folder.diagnosis(person("bad birth", "1960-02-30"))
    folder.drug(people["bad birth"])
    folder.diagnosis(person("bad death", DEATHDATE="1950-01-01"))
    for start in ("2019-02-30", "", "2099-01-01", "1950-01-01"):
        folder.diagnosis(person("bad diagnosis date") if start == "2019-02-30" else people["bad diagnosis date"], start)
    folder.diagnosis(person("blank diagnosis code"), code="")
    folder.drug(person("stops first"), STOP="2016-02-01")
    folder.drug(person("ongoing"))
    folder.drug(person("brand"), code="749762", text="Seasonique 91 Day Pack")
    folder.drug(person("no name"), text="")
    folder.drug(person("unseen brand"), code="861027", text="Zyzzyglucon 500 MG Oral Tablet")
    folder.drug(person("strange drug"), code="1", text="Zyzzyvamab 5 MG Oral Tablet")
    folder.lab(person("new test"), code="new-1", value="5", unit="mg")
    folder.lab(people["new test"], date="2017-01-01", code="new-1", value="6", unit="mg")
    folder.lab(people["new test"], date="2018-01-01", code="new-1", value="7", unit="oz")

    folder.diagnosis(person("clash"))
    folder.patient(len(people), birth="1999-09-09")
    people["stranger"] = "not-in-the-patient-file"
    folder.diagnosis(people["stranger"])
    folder.drug(people["stranger"])
    folder.lab(people["stranger"])
    folder.diagnosis("")
    return build(folder)


@pytest.mark.parametrize("name", LABS)
def test_lab_rules(messy: Built, people: dict[str, str], name: str) -> None:
    _, reject, flags, stored = LABS[name]
    assert messy.rules("rejects", people[name]) == ([reject] if reject else [])
    assert messy.rules("flags", people[name]) == flags
    found = messy.rows("observations", people[name], "round(value_num, 3), value_text, unit")
    assert found == ([stored] if stored else [])


@pytest.mark.parametrize(
    ("code", "value", "unit", "stored"),
    [
        ("8480-6", "120", "mmHg", (120, "mm[Hg]")),
        ("8310-5", "98.6", "°F", (37, "Cel")),
        ("8310-5", "98.6", "F", (37, "Cel")),
        ("8310-5", "37", "C", (37, "Cel")),
        ("4548-4", "6.5", "percent", (6.5, "%")),
        ("4548-4", "48", "MMOL/MOL", (6.543, "%")),
        ("2339-0", "5.5", "mmol/L", (99.088, "mg/dL")),
        ("2093-3", "5.2", "mmol/L", (201.084, "mg/dL")),
        ("2571-8", "1.7", "mmol/L", (150.569, "mg/dL")),
        ("2160-0", "88.4", "umol/L", (1, "mg/dL")),
        ("3094-0", "5", "mmol/L", None),  # urea is not cholesterol: no formula of its own, so rejected
        ("10834-0", "3", "kg", None),  # only g/L and g/dL labels can be swapped
        ("10834-0", "30", "G/DL", (3, "g/dL")),
    ],
)
def test_units_other_laboratories_use(build: Builder, code: str, value: str, unit: str, stored: tuple[float, str] | None) -> None:
    folder = Folder()
    patient = folder.patient(1)
    folder.lab(patient, code=code, value=value, unit=unit)
    built = build(folder)
    assert built.rows("observations", patient, "round(value_num, 3), unit") == ([stored] if stored else [])
    assert built.rules("rejects", patient) == ([] if stored else ["WRONG_UNIT"])


@pytest.mark.parametrize(
    ("name", "rejects", "flags"),
    [
        ("two answers", [], ["CONFLICTING_RESULT", "CONFLICTING_RESULT"]),
        ("repeat", ["EXACT_REPEAT"], []),
        ("dead", [], ["AFTER_DEATH"]),
        ("bad birth", [], ["BIRTH_DATE_BLANKED"]),
        ("bad death", [], ["DEATH_DATE_BLANKED"]),
        ("bad diagnosis date", ["BEFORE_BIRTH", "FUTURE_DATE", "IMPOSSIBLE_DATE", "MISSING_DATE"], []),
        ("blank diagnosis code", ["MISSING_CODE"], []),
        ("stops first", [], ["STOP_DATE_BLANKED"]),
        ("ongoing", [], []),
        ("brand", [], ["BRAND_NAME"]),
        ("no name", [], ["NAMED_FROM_CODE"]),
        ("strange drug", [], ["UNMAPPED_DRUG"]),
        ("new test", ["UNIT_NEEDS_REVIEW"], []),
        ("unseen brand", [], ["NAMED_FROM_CODE"]),
        ("clash", ["CONFLICTING_PATIENT", "CONFLICTING_PATIENT", "PATIENT_REJECTED"], []),
        ("stranger", ["UNKNOWN_PATIENT"] * 3, []),
    ],
)
def test_other_rules(messy: Built, people: dict[str, str], name: str, rejects: list[str], flags: list[str]) -> None:
    assert messy.rules("rejects", people[name]) == rejects
    assert messy.rules("flags", people[name]) == flags


def test_a_bad_optional_field_does_not_lose_the_record(messy: Built, people: dict[str, str]) -> None:
    assert messy.rows("medications", people["bad birth"], "age") == [(None,)]
    assert messy.rows("patients", people["bad death"], "death_date") == [(None,)]
    assert messy.rows("conditions", people["bad diagnosis date"], "code") == []
    assert messy.rows("medications", people["stops first"], "stop_date, ingredients") == [(None, ["metformin"])]
    assert messy.rows("medications", people["no name"], "ingredients") == [(["metformin"],)]
    assert messy.rows("medications", people["unseen brand"], "ingredients") == [(["metformin"],)]
    assert messy.rows("medications", people["strange drug"], "ingredients, strength, form") == [([], "5 mg", "oral tablet")]


def test_every_row_is_accounted_for(messy: Built) -> None:
    with (messy.out / OWNER_ONLY / "rejects.csv").open(encoding="utf-8", newline="") as file:
        logged = [row["file"] for row in csv.DictReader(file)]
    for tally in messy.result.tallies:
        assert tally.read == tally.loaded + tally.repeats + tally.rejected
        assert tally.read == len((messy.data / f"{tally.file}.csv").read_text(encoding="utf-8").splitlines()) - 1
        assert logged.count(tally.file) == tally.repeats + tally.rejected


def test_the_logs_say_where_and_what_but_never_the_value(messy: Built, people: dict[str, str]) -> None:
    text = (messy.out / OWNER_ONLY / "rejects.csv").read_text(encoding="utf-8")
    with (messy.out / OWNER_ONLY / "rejects.csv").open(encoding="utf-8", newline="") as file:
        row = next(row for row in csv.DictReader(file) if row["patient_id"] == messy.id_of(people["48 percent"]))
    lines = (messy.data / "observations.csv").read_text(encoding="utf-8").splitlines()
    assert people["48 percent"] in lines[int(row["line"]) - 1]
    assert (row["file"], row["column"]) == ("observations", "VALUE")
    assert people["stranger"] not in text


def test_the_report_lists_every_rule_and_everything_unfamiliar(messy: Built) -> None:
    report = (messy.out / "report.md").read_text(encoding="utf-8")
    assert all(f"| `{rule}` |" in report for rule in RULES)
    assert "- Zyzzyvamab 5 MG Oral Tablet (under 10 rows)" in report
    assert "- new-1 " in report
    assert "- 1 prescriptions are for a drug that was not recognised" in report
    assert messy.result.doubts != []
    assert "results set aside because their unit differs" in report
    assert "- new-1 (under 10 rows)" in report


def test_every_reject_rule_is_tested_somewhere() -> None:
    tests = "".join(path.read_text(encoding="utf-8") for path in Path(__file__).parent.glob("test_*.py"))
    assert [name for name in RULES if f'"{name}"' not in tests] == []
    assert {rule.action for rule in RULES.values()} >= {REJECT, REMOVE}


# Broken files


def test_broken_lines_lose_only_themselves(build: Builder) -> None:
    folder = Folder()
    for number in range(1, 5):
        folder.diagnosis(folder.patient(number))
    built = build(folder)
    conditions = built.data / "conditions.csv"
    patient = "00000000-0000-4000-8000-000000000001"
    with conditions.open("ab") as file:
        file.write(b"2015-01-10,,only,three\n")
        file.write(f'2015-01-10,,{patient},v,1,"never closed\n'.encode())
        file.write(f"2015-01-10,,{patient},v,2,bad \xff byte\n".encode("latin-1"))
        file.write(f'2015-01-10,,{patient},v,3,"closed, with a comma\nand a new line"\n'.encode())
        file.write(b"\n")
        file.write(f"2015-01-10,,{patient},v,4,last line without an ending".encode())
    again = build(built.data)
    with (again.out / OWNER_ONLY / "rejects.csv").open(encoding="utf-8", newline="") as file:
        assert [(row["line"], row["rule"]) for row in csv.DictReader(file)] == [
            ("6", "WRONG_COLUMN_COUNT"),
            ("7", "BROKEN_QUOTE"),
            ("8", "BAD_ENCODING"),
        ]
    assert [code for (code,) in again.rows("conditions", patient, "code")] == ["3", "4", DIABETES[0]]
    assert again.result.tallies[1].read == 9


def test_a_folder_that_cannot_be_used_is_explained(tmp_path: Any) -> None:
    db = duckdb.connect()
    with pytest.raises(InputError, match="does not exist"):
        load_folder(db, tmp_path / "nowhere", tmp_path)
    with pytest.raises(InputError, match="no patients.csv, conditions.csv"):
        load_folder(db, tmp_path, tmp_path)
    Folder().write(tmp_path)
    (tmp_path / "patients.csv").write_text("Id,BIRTHDATE\n", encoding="utf-8")
    with pytest.raises(InputError, match="patients.csv has no column DEATHDATE, SSN"):
        load_folder(db, tmp_path, tmp_path)


def test_a_blank_patient_id_is_rejected(messy: Built) -> None:
    with (messy.out / OWNER_ONLY / "rejects.csv").open(encoding="utf-8", newline="") as file:
        assert [row["patient_id"] for row in csv.DictReader(file) if row["rule"] == "MISSING_PATIENT_ID"] == [""]


# Reference tables


@pytest.mark.parametrize(
    ("text", "ingredients", "strength", "form"),
    [
        ("Metformin HCl 500 MG Extended Release Oral Tablet", ["metformin"], "500 mg", "extended release oral tablet"),
        ("METFORMIN HCl", ["metformin"], None, None),
        ("Glucophage 500 MG Oral Tablet", ["metformin"], "500 mg", "oral tablet"),
        ("sitagliptin 50 MG / metformin 1000 MG [Janumet]", ["metformin", "sitagliptin"], "50 mg / 1000 mg", None),
        ("Metforminx 500 MG", [], "500 mg", None),
        ("non-metformin tablet", [], None, "tablet"),
        ("", [], None, None),
    ],
)  # fmt: skip
def test_drug_names(text: str, ingredients: list[str], strength: str | None, form: str | None) -> None:
    drug = read_drug_name(text)
    assert (list(drug.ingredients), drug.strength, drug.form) == (ingredients, strength, form)


def test_a_half_known_combination_is_reported() -> None:
    assert read_drug_name("metformin 500 MG / zyzzyvamab 5 MG Oral Tablet").complete is False


def test_the_tables_are_consistent() -> None:
    units = lab_units()
    assert all(conversion["to"] in units.values() for conversion in lab_rules()["conversions"])
    assert all(rule["test"] in units for name in ("swapped_labels", "limits") for rule in lab_rules()[name])
    assert set(HEADERS) == set(FILES)
    for name, header in HEADERS.items():
        assert {column.upper() for column in header.split(",")} <= set(COLUMNS[name])
    assert all(re.fullmatch(r"[A-Z_]+", rule) for rule in RULES)
