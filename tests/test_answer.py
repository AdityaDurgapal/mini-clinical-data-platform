"""The research question, on data small enough to check by hand."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from conftest import AS_OF, Builder, Built

from clinical.pipeline import run
from clinical.questions import RESEARCH_QUESTION, STORE_FILE, Question, _patients_meeting, ask, open_store
from clinical.sample import ANSWER, HEADERS, Folder, sample_folder


def test_the_hand_worked_answer(sample: Built) -> None:
    assert sample.result.answer.count == ANSWER == 12


@pytest.mark.parametrize("number", range(1, 19 + 1))
def test_each_patient_counts_or_not_for_the_stated_reason(sample: Built, number: int) -> None:
    patient = sample.id_of(f"00000000-0000-4000-8000-{number:012d}")
    with open_store(sample.out) as db:
        meets_all = all(
            (patient,) in db.execute(*_patients_meeting(db, condition)).fetchall() for condition in RESEARCH_QUESTION.has
        )
    assert meets_all == (number <= 12)


def test_moving_dates_changes_the_dates_but_not_the_answer(sample: Built, build: Builder) -> None:
    plain = build(sample.data, shift=False)
    assert plain.result.answer == sample.result.answer
    # Born 2000-03-01, started 2018-03-01: still 18, whatever the shift.
    patient = "00000000-0000-4000-8000-000000000011"
    [(moved, age)] = sample.rows("medications", patient, "date::VARCHAR, age")
    [(real, plain_age)] = plain.rows("medications", patient, "date::VARCHAR, age")
    assert real == "2018-03-01" != moved
    assert age == plain_age == 18


def test_a_second_folder_owes_nothing_to_the_first(sample: Built, build: Builder) -> None:
    other = sample_folder()
    for number in (101, 102, 103):
        patient = other.patient(number)
        other.diagnosis(patient)
        other.drug(patient)
        other.lab(patient)
    alone = build(other)
    shutil.copytree(sample.out, alone.out.parent / "used")
    after_first = run(alone.data, alone.out.parent / "used", alone.key, AS_OF)
    assert after_first.answer == alone.result.answer
    assert after_first.answer.count == ANSWER + 3
    assert after_first.tallies == alone.result.tallies


@pytest.mark.parametrize("people", [0, 9, 10])
def test_small_answers_are_refused_and_ten_is_allowed(build: Builder, people: int) -> None:
    folder = Folder()
    for number in range(1, people + 1):
        patient = folder.patient(number)
        folder.diagnosis(patient)
        folder.drug(patient)
        folder.lab(patient)
    for number in range(100, 100 + (20 if people else 0)):
        folder.patient(number)
    answer = build(folder).result.answer
    assert answer.count == (10 if people == 10 else None)


def test_harmless_layout_differences_change_nothing(sample: Built, build: Builder, tmp_path: Path) -> None:
    """Columns reversed, header in lower case, Windows line endings, a byte-order mark, and an extra column."""
    for name in HEADERS:
        lines = (sample.data / f"{name}.csv").read_text(encoding="utf-8").splitlines()
        changed = [",".join(reversed(line.split(","))) for line in lines]
        changed = [f"{changed[0].lower()},email", *(f"{line},someone@example.com" for line in changed[1:])]
        (tmp_path / f"{name}.csv").write_bytes(b"\xef\xbb\xbf" + "\r\n".join(changed).encode())
    other = build(tmp_path)
    assert other.result.answer == sample.result.answer
    report = (other.out / "report.md").read_text(encoding="utf-8")
    assert "- patients.csv: EMAIL" in report
    assert "someone@example.com" not in report
    with open_store(sample.out) as first, open_store(other.out) as second:
        for table in HEADERS:
            query = f"SELECT * FROM {table} ORDER BY ALL"
            assert first.execute(query).fetchall() == second.execute(query).fetchall()


def test_other_questions_need_no_new_code(sample: Built, tmp_path: Path) -> None:
    def count(*has: str, without: tuple[str, ...] = ()) -> int | None:
        fresh = tmp_path / str(len(list(tmp_path.iterdir())))  # its own query log, so earlier questions do not matter
        fresh.mkdir()
        shutil.copyfile(sample.out / STORE_FILE, fresh / STORE_FILE)
        return ask(fresh, Question(has, without)).count

    lab = "lab 4548-4 > 5.7 % after drug metformin"
    assert count("drug metformin") == 18  # 1 to 17 and 19
    assert count("diagnosis 44054006", "drug metformin") == 17
    assert count(lab) == 14  # patients 1 to 12, 13 and 17
    assert count(f"{lab} within 184 days") == 13  # 13 had the test 549 days after the first start
    assert count(f"{lab} within 183 days") is None  # 1 March to 1 September is 184 days
    assert count("lab 4548-4 <= 5.7 %") == 22
    assert count("lab 4548-4", without=("drug metformin",)) == 22  # 18 and the 21 healthy ones
    assert count("drug metformin", "sex M", without=("diagnosis 15777000",)) is None
    assert count("age >= 50", without=("drug metformin",)) is not None
