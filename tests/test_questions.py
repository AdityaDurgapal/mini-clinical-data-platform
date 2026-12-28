"""Researchers get a count or a refusal, and refusals give nothing away."""

from __future__ import annotations

import json
import operator
import random
import shutil
import sqlite3
from contextlib import closing
from datetime import date
from fractions import Fraction
from itertools import combinations
from pathlib import Path
from typing import Any, ClassVar

import duckdb
import pytest
from conftest import AS_OF, Builder, Built
from fastapi.testclient import TestClient

from clinical.api import create_app
from clinical.config import MIN_COUNT
from clinical.history import combine_to_few
from clinical.pipeline import run
from clinical.questions import REFUSAL, STORE_FILE, Answer, Question, QuestionError, ask, find_codes, open_store
from clinical.sample import Folder


@pytest.fixture
def out(sample: Built, tmp_path: Path) -> Path:
    """A copy of the sample store."""
    (tmp_path / STORE_FILE).parent.mkdir()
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
        ("drug metformin within 30 days", "Not understood"),
        ("lab 4548-4 after drug metformin first", "Not understood"),
        ("drug metformin age 18", "Not understood"),
    ],
)
def test_invalid_conditions_are_explained(out: Path, history: Path, condition: str, message: str) -> None:
    with pytest.raises(QuestionError, match=message):
        ask(out, Question(has=(condition,)), history)
    assert list(history.iterdir()) == []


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


def test_two_results_on_the_first_day_both_count_as_first(build: Builder) -> None:
    folder = Folder()
    for number in range(1, 31):
        patient = folder.patient(number)
        for value in ("5.0", "9.0") if number <= 10 else ():
            folder.lab(patient, value=value)
    out = build(folder).out
    assert ask(out, Question(has=("lab 4548-4 > 7 % first",))).count == 10
    assert ask(out, Question(has=("lab 4548-4 < 7 % first",))).count == 10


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


def test_every_refusal_looks_the_same(out: Path, history: Path) -> None:
    client = TestClient(create_app(out, history))
    assert client.post("/count", json={"has": ["drug metformin"]}).json()["count"] == 18
    nobody = client.post("/count", json={"has": ["diagnosis 123"]})
    one = client.post("/count", json={"has": ["diagnosis 15777000"]})
    nearly_everyone = client.post("/count", json={"without": ["diagnosis 15777000"]})
    too_close = client.post("/count", json={"has": ["drug metformin", "diagnosis 44054006"]})  # 17, one fewer than 18
    assert nobody.status_code == one.status_code == nearly_everyone.status_code == too_close.status_code == 200
    assert nobody.content == one.content == nearly_everyone.content == too_close.content
    assert nobody.json() == {"refused": True, "count": None, "groups": {}, "message": REFUSAL}


def test_a_threshold_sweep_is_stopped(build: Builder, history: Path) -> None:
    folder = Folder()
    for number in range(1, 41):
        folder.lab(folder.patient(number), value=f"{6 + number / 10}")
    out = build(folder).out
    answers = [
        ask(out, Question(has=(f"lab 4548-4 > {value} %",)), history).count for value in ("7.0", "7.1", "7.2", "8.0", "7.0")
    ]
    assert answers == [30, None, None, 20, 30]


def test_the_history_is_kept_apart_and_never_holds_a_small_count(out: Path, history: Path) -> None:
    ask(out, Question(has=("drug metformin",)), history)
    ask(out, Question(has=("diagnosis 15777000",)), history)
    assert [path for path in out.rglob("*") if path.is_file()] == [out / STORE_FILE]
    [file] = history.iterdir()
    with closing(sqlite3.connect(file)) as log:
        assert log.execute("SELECT outcome FROM questions").fetchall() == [("answered",), ("refused",)]
        assert [len(json.loads(ids)) for (ids,) in log.execute("SELECT patients FROM answered")] == [18]


@pytest.mark.parametrize(
    "condition",
    ['lab 72166-2 is "Jane Doe"', "drug jane doe", "state jane doe", "lab 4548-4 after drug jane doe", "diagnosis jane-doe"],
)
def test_a_name_typed_into_a_question_is_not_stored_anywhere(out: Path, history: Path, condition: str) -> None:
    client = TestClient(create_app(out, history))
    either = f"drug metformin or {condition}"
    for body in ({"has": [condition]}, {"has": ["drug metformin"], "without": [condition]}, {"has": [either]}):
        assert client.post("/count", json=body).status_code == 200
    files = [path for folder in (out, history) for path in folder.rglob("*") if path.is_file()]
    assert len(files) == 2
    assert [path.name for path in files if b"jane" in path.read_bytes().lower()] == []


@pytest.mark.parametrize("typo", ["drug metforminnn", "sex female", "diagnosis 123", "lab 4548-4 > 99 %"])
def test_a_typing_error_in_without_does_not_give_a_wrong_number(out: Path, typo: str) -> None:
    """Leaving out nobody would answer 18, as if the condition had worked."""
    assert ask(out, Question(has=("drug metformin",), without=(typo,))).count is None
    assert ask(out, Question(has=(f"drug metformin or {typo}",))).count is None


def test_either_of_two_and_a_word_for_several_drugs(build: Builder) -> None:
    folder = Folder()
    for number in range(1, 61):
        patient = folder.patient(number)
        if number <= 20:
            folder.drug(patient)
        if 11 <= number <= 40:
            folder.drug(patient, code="865098", text="Insulin Lispro 100 UNT/ML Injectable Solution [Humalog]")
    out = build(folder).out
    assert ask(out, Question(has=("drug metformin or drug insulin",))).count == 40
    assert ask(out, Question(has=("drug metformin", "drug insulin"))).count == 10
    assert ask(out, Question(without=("drug metformin OR drug insulin lispro",))).count == 20


# Several answers together


def test_three_answers_cannot_be_combined_to_find_a_small_group(build: Builder, history: Path) -> None:
    """The total minus one large group minus another leaves 3 people. No two of these answers are close."""
    out = groups_of(build, {"white": 30, "black": 20, "native": 3}, others=20)
    sick = "diagnosis 44054006"
    assert ask(out, Question(has=(sick,)), history).count == 53
    assert ask(out, Question(has=(sick, "race white")), history).count == 30
    assert ask(out, Question(has=(sick, "race black")), history).count is None
    assert ask(out, Question(has=("race black",)), history).count == 40  # says nothing about the 3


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


def test_six_answers_cannot_be_combined_to_find_a_small_group(build: Builder, history: Path) -> None:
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
    answers = [ask(out, Question(has=(f"diagnosis {code}",)), history).count for code in range(901, 907)]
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


def test_the_number_of_answers_is_limited(build: Builder, monkeypatch: pytest.MonkeyPatch, history: Path) -> None:
    monkeypatch.setattr("clinical.questions.MAX_ANSWERS", 1)
    out = groups_of(build, {"white": 30, "black": 20}, others=20)
    assert ask(out, Question(has=("race white",)), history).count == 50
    assert ask(out, Question(has=("race white",)), history).count == 50
    for condition in ("race black", "diagnosis 1"):  # a large and an empty group get the same message
        with pytest.raises(QuestionError, match="limit of 1 answers"):
            ask(out, Question(has=(condition,)), history)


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


def test_questions_are_only_compared_when_asked_to(out: Path) -> None:
    """The rule in the brief is a minimum of 10. Comparing questions is an extra, and off unless --strict is used."""
    assert ask(out, Question(has=("drug metformin",))).count == 18
    assert ask(out, Question(has=("drug metformin", "diagnosis 44054006"))).count == 17
    assert ask(out, Question(has=("drug metformin",))).count == 18
    assert [path for path in out.rglob("*") if path.is_file()] == [out / STORE_FILE]  # nothing is kept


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


def test_a_hidden_group_cannot_be_found_by_subtraction(build: Builder, history: Path) -> None:
    out = groups_of(build, {"white": 30, "black": 20, "asian": 12, "native": 3}, others=20)
    assert ask(out, DIABETES, history) == Answer(65, {"asian": None, "black": 20, "native": None, "white": 30})
    # Asking for the second hidden group directly would give the first one away.
    assert ask(out, Question(has=("diagnosis 44054006", "race asian")), history).count is None
    assert ask(out, Question(has=("diagnosis 44054006", "race black")), history).count == 20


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


# Any question: compared with a separate count in plain Python, straight from the invented source rows


def test_random_questions_agree_with_a_separate_count(build: Builder, tmp_path: Path) -> None:
    source = RandomPatients(seed=1)
    out = build(source.folder, as_of=AS_OF).out
    answered = 0
    for number in range(60):
        question, expected, optional = source.question()
        allowed = len(expected) >= MIN_COUNT and min(map(len, optional), default=MIN_COUNT) >= MIN_COUNT
        assert ask(out, question).count == (len(expected) if allowed else None), question
        answered += allowed
        if 0 < len(source.people) - len(expected) < MIN_COUNT:
            allowed = False  # the total is public, so with --strict the few others must not follow from it
        assert ask(out, question, tmp_path / str(number)).count == (len(expected) if allowed else None), question
    assert 15 < answered < 50  # both outcomes are really tested


def test_random_sessions_never_give_a_small_group_away(build: Builder, tmp_path: Path) -> None:
    """Many questions with breakdowns, one after the other. Everything shown so far must not add up to a small group."""
    source = RandomPatients(seed=2)
    out = build(source.folder, as_of=AS_OF).out
    shown_groups = 0
    for session in range(5):
        published = [frozenset(source.people)]
        for _ in range(12):
            question, expected, _ = source.question(by=source.chance.choice([None, "sex", "race", "age"]))
            answer = ask(out, question, tmp_path / str(session))
            if answer.count is None:
                assert set(answer.groups.values()) <= {None}
                continue
            assert answer.count == len(expected)
            published.append(expected)
            for name, count in answer.groups.items():
                group = frozenset(who for who in expected if source.group_of(who, str(question.by)) == name)
                if count is not None:
                    assert count == len(group) >= MIN_COUNT
                    published.append(group)
                    shown_groups += 1
        assert not combine_to_few(published)
    assert shown_groups > 5


class RandomPatients:
    """Invented patients with few different dates, so that events on the same day, before and after are all common."""

    DAYS = (date(2010, 1, 1), date(2012, 2, 29), date(2015, 6, 15), date(2015, 6, 16), date(2016, 6, 14), date(2020, 1, 1))
    DRUGS: ClassVar = {
        "metformin": ("860975", "Metformin 500 MG Oral Tablet"),
        "lisinopril": ("314076", "lisinopril 10 MG Oral Tablet"),
    }
    CODES = ("44054006", "59621000")

    def __init__(self, seed: int) -> None:
        self.chance = chance = random.Random(seed)  # noqa: S311 (not used for secrets)
        self.folder = Folder()
        self.people: dict[str, dict[str, Any]] = {}
        self.events: dict[tuple[str, str], list[tuple[str, date, float]]] = {}
        for number in range(1, 201):
            born = date(chance.choice((1925, 1950, 1970, 1997, 1998)), chance.randint(1, 12), chance.randint(1, 28))
            facts: dict[str, Any] = {
                "born": born,
                "sex": chance.choice("FM"),
                "race": chance.choice(("white", "white", "black", "asian")),
            }
            who = self.folder.patient(number, born.isoformat(), facts["sex"], RACE=facts["race"])
            self.people[who] = facts
            for name, (code, text) in self.DRUGS.items():
                for day in chance.sample(self.DAYS, chance.choice((0, 1, 1, 2, 3))):
                    self.folder.drug(who, day.isoformat(), code, text)
                    self._add("drug", name, who, day)
            for code in self.CODES:
                if chance.random() < 0.6:
                    day = chance.choice(self.DAYS)
                    self.folder.diagnosis(who, day.isoformat(), code, "Invented")
                    self._add("diagnosis", code, who, day)
            for day in chance.choices(self.DAYS, k=chance.randint(0, 5)):  # sometimes two results on one day
                value = chance.randint(40, 90) / 10
                if chance.random() < 0.3:  # the other unit
                    raw = chance.randint(20, 75)
                    value = round(raw * 0.09148 + 2.152, 4)
                    self.folder.lab(who, day.isoformat(), str(raw), "mmol/mol")
                else:
                    self.folder.lab(who, day.isoformat(), str(value))
                self._add("lab", "4548-4", who, day, value)

    def _add(self, kind: str, name: str, who: str, day: date, value: float = 0) -> None:
        self.events.setdefault((kind, name), []).append((who, day, value))

    def age(self, who: str, day: date) -> int:
        born: date = self.people[who]["born"]
        return day.year - born.year - ((day.month, day.day) < (born.month, born.day))

    def group_of(self, who: str, by: str) -> str:
        if by != "age":
            return str(self.people[who][by])
        tens = self.age(who, date.fromisoformat(AS_OF)) // 10 * 10
        return "90+" if tens >= 90 else f"{tens}-{tens + 9}"

    def question(self, by: str | None = None) -> tuple[Question, frozenset[str], list[set[str]]]:
        has = [self._condition() for _ in range(self.chance.randint(1, 3))]
        either = []
        if self.chance.random() < 0.3:
            (one, first), (two, second) = has[0], self._condition()
            has[0] = (f"{one} or {two}", first | second)
            either = [first, second]
        without = [self._condition() for _ in range(self.chance.choice((0, 0, 1)))]
        patients = set(self.people).intersection(*(who for _, who in has)).difference(*(who for _, who in without))
        question = Question(tuple(text for text, _ in has), tuple(text for text, _ in without), by)
        return question, frozenset(patients), [*either, *(who for _, who in without)]

    def _condition(self) -> tuple[str, set[str]]:
        chance, today = self.chance, date.fromisoformat(AS_OF)
        compare = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le}
        if chance.random() < 0.15:
            sex = chance.choice("FM")
            return f"sex {sex}", {who for who, facts in self.people.items() if facts["sex"] == sex}
        if chance.random() < 0.15:
            op, limit = chance.choice([(">=", 90), ("<", 90), (">", 60), ("<=", 54)])
            return f"age {op} {limit}", {who for who in self.people if compare[op](self.age(who, today), limit)}

        kind, name = chance.choice(sorted(self.events))
        text, rows = f"{kind} {name}", self.events[kind, name]
        first = {who: min(day for other, day, _ in rows if other == who) for who, _, _ in rows}
        if kind == "lab" and chance.random() < 0.7:
            op, level = chance.choice(sorted(compare)), chance.randint(45, 85) / 10
            text += f" {op} {level} %"
            rows = [row for row in rows if compare[op](row[2], level)]
        if chance.random() < 0.4:  # the first record of all, whatever its value
            text += " first"
            rows = [row for row in rows if row[1] == first[row[0]]]
        if chance.random() < 0.4:
            op, limit = chance.choice(sorted(compare)), chance.choice((18, 40, 65))
            text += f" age {op} {limit}"
            rows = [row for row in rows if compare[op](self.age(row[0], row[1]), limit)]
        if chance.random() < 0.5:
            anchor = chance.choice(sorted(self.events))
            order, sign = chance.choice((("after", 1), ("before", -1)))
            starts: dict[str, date] = {}
            for who, day, _ in self.events[anchor]:
                starts[who] = min(day, starts.get(who, day))
            days = chance.choice((None, 1, 365, 2000))
            text += f" {order} {anchor[0]} {anchor[1]}" + (f" within {days} days" if days else "")
            rows = [row for row in rows if row[0] in starts and 0 < sign * (row[1] - starts[row[0]]).days <= (days or 99999)]
        return text, {who for who, _, _ in rows}
