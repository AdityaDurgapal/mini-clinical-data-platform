"""Researchers get a count or a refusal, and refusals give nothing away."""

from __future__ import annotations

import json
import random
import shutil
import sqlite3
from contextlib import closing
from fractions import Fraction
from itertools import combinations
from pathlib import Path

import duckdb
import pytest
from conftest import Builder, Built
from fastapi.testclient import TestClient

from clinical.api import create_app
from clinical.history import combine_to_few
from clinical.pipeline import run
from clinical.questions import REFUSAL, STORE_FILE, Answer, Question, QuestionError, ask, find_codes, open_store
from clinical.sample import Folder


@pytest.fixture
def out(sample: Built, tmp_path: Path) -> Path:
    """A copy of the sample store. The question history is empty; see conftest."""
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
def test_invalid_conditions_are_explained(out: Path, private: Path, condition: str, message: str) -> None:
    with pytest.raises(QuestionError, match=message):
        ask(out, Question(has=(condition,)))
    assert list(private.iterdir()) == []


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


def test_the_history_is_kept_apart_and_never_holds_a_small_count(out: Path, private: Path) -> None:
    ask(out, Question(has=("drug metformin",)))
    ask(out, Question(has=("diagnosis 15777000",)))
    assert [path.name for path in out.iterdir()] == [STORE_FILE]
    [history] = private.iterdir()
    with closing(sqlite3.connect(history)) as log:
        assert log.execute("SELECT outcome FROM questions").fetchall() == [("answered",), ("refused",)]
        assert [len(json.loads(ids)) for (ids,) in log.execute("SELECT patients FROM answered")] == [18]


@pytest.mark.parametrize(
    "condition",
    ['lab 72166-2 is "Jane Doe"', "drug jane doe", "state jane doe", "lab 4548-4 after drug jane doe", "diagnosis jane-doe"],
)
def test_a_name_typed_into_a_question_is_not_stored_anywhere(out: Path, private: Path, condition: str) -> None:
    client = TestClient(create_app(out))
    for body in ({"has": [condition]}, {"has": ["drug metformin"], "without": [condition]}):
        assert client.post("/count", json=body).status_code == 200
    files = [path for folder in (out, private) for path in folder.rglob("*") if path.is_file()]
    assert len(files) == 2
    assert [path.name for path in files if b"jane" in path.read_bytes().lower()] == []


# Several answers together


def test_three_answers_cannot_be_combined_to_find_a_small_group(build: Builder) -> None:
    """The total minus one large group minus another leaves 3 people. No two of these answers are close."""
    out = groups_of(build, {"white": 30, "black": 20, "native": 3}, others=20)
    sick = "diagnosis 44054006"
    assert ask(out, Question(has=(sick,))).count == 53
    assert ask(out, Question(has=(sick, "race white"))).count == 30
    assert ask(out, Question(has=(sick, "race black"))).count is None
    assert ask(out, Question(has=("race black",))).count == 40  # says nothing about the 3


@pytest.mark.parametrize(
    ("answers", "few"),
    [
        ([range(100), range(40)], False),
        ([range(100), range(95)], True),
        ([range(53), range(30), range(30, 50)], True),  # total - white - black
        ([range(60), range(30), range(30, 50)], False),  # the same with 10 left over
        ([range(100), range(20), range(20, 40), range(40, 60), range(60, 97)], True),  # four groups
        ([range(100), range(30), range(25, 60)], False),  # 5 overlap, but nothing gives that away
        ([range(100), range(30), range(25, 60), range(60)], True),  # A + B - (A or B) = the 5 in both
    ],
)
def test_combining_answers(answers: list[range], few: bool) -> None:
    assert combine_to_few([frozenset(map(str, answer)) for answer in answers]) is few


def test_six_answers_cannot_be_combined_to_find_a_small_group(build: Builder) -> None:
    """Q2 - Q1 - Q4 + Q6 leaves E and F, 6 people. No two answers are close, and no single equation shows it."""
    sizes = {"A": 8, "B": 11, "C": 2, "D": 6, "E": 3, "F": 3, "G": 8}
    questions = ("CG", "ACEF", "AFG", "ABC", "CDE", "BCG")
    folder, number = Folder(), 0
    for group, size in sizes.items():
        for _ in range(size):
            number += 1
            patient = folder.patient(number)
            for code, groups in enumerate(questions, 901):
                if group in groups:
                    folder.diagnosis(patient, code=str(code), text=f"Invented {code}")
    out = build(folder).out
    answers = [ask(out, Question(has=(f"diagnosis {code}",))).count for code in range(901, 907)]
    assert answers[:3] == [10, 16, 19]
    assert None in answers[3:]


@pytest.mark.parametrize("seed", range(150))
def test_the_combination_check_agrees_with_trying_every_group(seed: int) -> None:
    """Compare with a separate, slow method: take every group of 1 to 9 and see if its count follows from the answers."""
    chance = random.Random(seed)  # noqa: S311 (not used for secrets)
    parts = {name: chance.randint(1, 12) for name in range(chance.randint(4, 8))}
    asked = [set(parts)] + [set(chance.sample(sorted(parts), chance.randint(1, len(parts)))) for _ in range(chance.randint(2, 6))]
    # Parts that are in exactly the same answers cannot be told apart, so they count as one.
    merged: dict[tuple[bool, ...], int] = {}
    for part, size in parts.items():
        key = tuple(part in answer for answer in asked)
        merged[key] = merged.get(key, 0) + size
    columns = list(merged)
    solved: list[list[Fraction]] = []
    for number in range(len(asked)):
        if any(left := _reduce([Fraction(column[number]) for column in columns], solved)):
            solved.append(left)
    expected = any(
        0 < sum(merged[column] for column in group) < 10
        and not any(_reduce([Fraction(column in group) for column in columns], solved))
        for size in range(1, len(columns) + 1)
        for group in combinations(columns, size)
    )
    people = {part: {f"{part}-{person}" for person in range(size)} for part, size in parts.items()}
    assert combine_to_few([frozenset().union(*(people[part] for part in answer)) for answer in asked]) is expected


def _reduce(row: list[Fraction], solved: list[list[Fraction]]) -> list[Fraction]:
    """Subtract multiples of earlier rows. Nothing is left if the row follows from them."""
    for other in solved:
        first = next(i for i, value in enumerate(other) if value)
        if row[first]:
            times = row[first] / other[first]
            row = [a - times * b for a, b in zip(row, other, strict=True)]
    return row


def test_a_question_that_cannot_be_checked_in_time_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = [frozenset(map(str, answer)) for answer in (range(100), range(55), range(48, 90))]
    assert combine_to_few(answers) is False
    pairs = [frozenset(f"{name}{i}" for i in range(6)) for name in "abcd"]
    ring = [pairs[0] | pairs[1], pairs[1] | pairs[2], pairs[2] | pairs[3]]  # 12 each, and no 6 can be split off
    assert combine_to_few(ring) is False
    monkeypatch.setattr("clinical.history.MAX_SEARCH", 0)
    assert combine_to_few(ring) is True


def test_the_number_of_answers_is_limited(build: Builder, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("clinical.questions.MAX_ANSWERS", 1)
    out = groups_of(build, {"white": 30, "black": 20}, others=20)
    assert ask(out, Question(has=("race white",))).count == 50
    assert ask(out, Question(has=("race white",))).count == 50
    for condition in ("race black", "diagnosis 1"):  # a large and an empty group get the same message
        with pytest.raises(QuestionError, match="limit of 1 answers"):
            ask(out, Question(has=(condition,)))


def test_running_again_on_the_same_files_continues_the_history(build: Builder, tmp_path: Path) -> None:
    folder = Folder()
    for number in range(1, 41):
        folder.lab(folder.patient(number), value=f"{6 + number / 10}")
    data, out, key = folder.write(tmp_path / "data"), tmp_path / "out", tmp_path / "private" / "id_key"
    first, close = (Question(has=(f"lab 4548-4 > {value} %",)) for value in ("7.0", "7.1"))
    run(data, out, key)
    assert ask(out, first, key.parent).count == 30
    run(data, out, key)
    assert ask(out, close, key.parent).count is None
    # Only the data owner can start again, and the old history is kept.
    run(data, out, key, new_history=True)
    assert ask(out, close, key.parent).count == 29
    assert len(list(key.parent.glob("history-*.sqlite"))) == 2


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
