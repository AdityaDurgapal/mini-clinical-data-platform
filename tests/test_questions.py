"""Researchers get a count or a refusal, and refusals give nothing away."""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import duckdb
import pytest
from conftest import Builder, Built
from fastapi.testclient import TestClient

from clinical.api import create_app
from clinical.questions import QUERY_LOG, REFUSAL, STORE_FILE, Answer, Question, QuestionError, ask, find_codes, open_store
from clinical.sample import Folder


@pytest.fixture
def out(sample: Built, tmp_path: Path) -> Path:
    """The sample store with an empty query log."""
    shutil.copyfile(sample.out / STORE_FILE, tmp_path / STORE_FILE)
    return tmp_path


@pytest.mark.parametrize(
    ("condition", "message"),
    [
        ("diagnosis 44054006'; DROP TABLE patients; --", "Not understood"),
        ("diagnosis 1 OR 1=1", "Not understood"),
        ("lab 4548-4 > NaN %", "Not understood"),
        ("lab 4548-4 > inf %", "Not understood"),
        ("lab 4548-4 > high %", "Not understood"),
        ("lab 4548-4 != 5 %", "Not understood"),
        ("lab 4548-4 > 5.7", "needs its unit"),
        ("lab 4548-4 > 5.7 after drug metformin", "needs its unit"),
        ("lab 4548-4 > 39 mmol/mol", "stored in %"),
        ("drug metformin > 5 mg", "Only a lab"),
        ("diagnosis type 2 diabetes", "written as its code"),
        ("age > 90", "one group"),
        ("drug metformin age >= 95", "one group"),
        ("patient P-0123456789abcdef0123", "Not understood"),
        ("", "Not understood"),
    ],
)
def test_invalid_conditions_are_explained(out: Path, condition: str, message: str) -> None:
    with pytest.raises(QuestionError, match=message):
        ask(out, Question(has=(condition,)))
    assert not (out / QUERY_LOG).exists()


def test_a_question_without_conditions_or_with_an_unknown_breakdown_is_invalid(out: Path) -> None:
    with pytest.raises(QuestionError, match="at least one"):
        ask(out, Question())
    with pytest.raises(QuestionError, match="one of"):
        ask(out, Question(has=("drug metformin",), by="patient_id"))


def test_patients_are_counted_once_however_many_records_they_have(build: Builder) -> None:
    folder = Folder()
    for number in range(1, 31):
        patient = folder.patient(number)
        if number <= 10:
            for year in range(2010, 2015):
                folder.lab(patient, f"{year}-01-01")
    assert ask(build(folder).out, Question(has=("lab 4548-4",))).count == 10


def test_first_means_the_first_record_of_all(build: Builder) -> None:
    folder = Folder()
    for number in range(1, 41):
        patient = folder.patient(number, "1990-01-01")
        if number <= 20:
            folder.drug(patient, "2000-01-01" if number <= 10 else "2010-01-01")
            folder.drug(patient, "2015-01-01")
    built = build(folder)
    assert ask(built.out, Question(has=("drug metformin first age >= 18",))).count == 10
    assert ask(built.out, Question(has=("drug metformin age >= 18",))).count == 20


def test_before_after_and_the_same_day(build: Builder) -> None:
    folder = Folder()
    for number in range(1, 61):
        patient = folder.patient(number)
        folder.drug(patient, "2016-03-01T10:00:00Z")
        folder.lab(patient, ("2016-02-29T23:59:59Z", "2016-03-01T23:59:59Z", "2016-03-02T00:00:00Z")[number % 3])
    out = build(folder).out
    assert ask(out, Question(has=("lab 4548-4 before drug metformin",))).count == 20
    assert ask(out, Question(has=("lab 4548-4 after drug metformin",))).count == 20
    assert ask(out, Question(has=("lab 4548-4 after drug metformin within 1 days",))).count == 20


def test_text_results_can_be_counted(build: Builder) -> None:
    folder = Folder()
    for number in range(1, 31):
        value = "Never smoker" if number <= 12 else "Former smoker"
        folder.lab(folder.patient(number), code="72166-2", value=value, unit="", kind="text")
    assert ask(build(folder).out, Question(has=('lab 72166-2 is "never smoker"',))).count == 12


# Refusals


def test_every_refusal_looks_the_same(out: Path) -> None:
    client = TestClient(create_app(out))
    assert client.post("/count", json={"has": ["drug metformin"]}).json()["count"] == 18
    nobody = client.post("/count", json={"has": ["diagnosis 123"]})
    one = client.post("/count", json={"has": ["diagnosis 15777000"]})
    nearly_everyone = client.post("/count", json={"without": ["diagnosis 15777000"]})
    too_close = client.post("/count", json={"has": ["drug metformin", "diagnosis 44054006"]})  # 17, one fewer than 18
    assert nobody.status_code == one.status_code == nearly_everyone.status_code == too_close.status_code == 200
    assert nobody.content == one.content == nearly_everyone.content == too_close.content
    assert nobody.json() == {"refused": True, "count": None, "groups": {}, "message": REFUSAL}


def test_a_threshold_sweep_is_stopped(build: Builder) -> None:
    folder = Folder()
    for number in range(1, 41):
        folder.lab(folder.patient(number), value=f"{6 + number / 10}")
    out = build(folder).out
    answers = [ask(out, Question(has=(f"lab 4548-4 > {value} %",))).count for value in ("7.0", "7.1", "7.2", "8.0", "7.0")]
    assert answers == [30, None, None, 20, 30]


def test_the_log_never_holds_a_small_count(out: Path) -> None:
    ask(out, Question(has=("drug metformin",)))
    ask(out, Question(has=("diagnosis 15777000",)))
    with closing(sqlite3.connect(out / QUERY_LOG)) as log:
        assert log.execute("SELECT outcome FROM questions").fetchall() == [("answered",), ("refused",)]
        assert [len(json.loads(ids)) for (ids,) in log.execute("SELECT patients FROM answered")] == [18]


# Breakdowns


def groups_of(build: Builder, races: dict[str, int], others: int = 0) -> Path:
    folder, number = Folder(), 0
    for race, count in races.items():
        for sick in [True] * count + [False] * others:
            number += 1
            patient = folder.patient(number, RACE=race)
            if sick:
                folder.diagnosis(patient)
    return build(folder).out


DIABETES = Question(has=("diagnosis 44054006",), by="race")


def test_a_hidden_group_cannot_be_found_by_subtraction(build: Builder) -> None:
    out = groups_of(build, {"white": 30, "black": 20, "asian": 12, "native": 3}, others=20)
    assert ask(out, DIABETES) == Answer(65, {"asian": None, "black": 20, "native": None, "white": 30})
    # Asking for the second hidden group directly would give the first one away.
    assert ask(out, Question(has=("diagnosis 44054006", "race asian"))).count is None
    assert ask(out, Question(has=("diagnosis 44054006", "race black"))).count == 20


def test_an_empty_group_is_hidden_like_a_small_one(build: Builder) -> None:
    out = groups_of(build, {"white": 30, "black": 20, "asian": 12, "native": 0}, others=20)
    assert ask(out, DIABETES) == Answer(62, {"asian": None, "black": 20, "native": None, "white": 30})


def test_large_groups_are_all_shown(build: Builder) -> None:
    out = groups_of(build, {"white": 30, "black": 20}, others=20)
    assert ask(out, DIABETES) == Answer(50, {"black": 20, "white": 30})


def test_a_refused_total_has_no_groups(out: Path) -> None:
    answer = ask(out, Question(has=("diagnosis 15777000",), by="sex"))
    assert answer == Answer(None, {"F": None, "M": None})


# The API


def test_the_api_offers_counts_and_codes_only(out: Path) -> None:
    app = create_app(out)
    assert set(app.openapi()["paths"]) == {"/count", "/codes"}
    client = TestClient(app)
    assert client.post("/count", json={"has": ["drug metformin"], "sql": "SELECT 1"}).status_code == 422
    assert client.post("/count", json={"has": ["drug metformin'"]}).status_code == 422
    assert client.post("/count", json={"has": ["sex F"] * 11}).status_code == 422
    assert client.get("/codes", params={"search": "hemoglobin"}).json() == [
        {"kind": "lab", "code": "4548-4", "description": "Hemoglobin A1c/Hemoglobin.total in Blood"}
    ]


def test_codes_of_rare_conditions_are_not_listed(out: Path) -> None:
    assert find_codes(out, "prediabetes") == []
    assert [code for _, code, _ in find_codes(out, "diabetes")] == ["44054006"]


def test_the_store_cannot_be_changed_through_a_question(out: Path) -> None:
    with open_store(out) as db, pytest.raises(duckdb.Error):
        db.execute("DELETE FROM patients").fetchall()
