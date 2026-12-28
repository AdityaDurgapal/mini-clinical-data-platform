"""The demo: the answer, thirteen bad inputs with our response to each, and the answer with date shifting off.

It works on a copy of the data, so the original files are never touched. The bad rows are invented.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import duckdb

from clinical.config import OWNER_ONLY
from clinical.identity import IdentityFinder
from clinical.pipeline import run
from clinical.privacy import load_key, made_up_id
from clinical.questions import RESEARCH_QUESTION, STORE_FILE, Question, QuestionError, ask, open_store
from clinical.release import ReleaseRefused, check_store, require
from clinical.sample import DIABETES, Folder, sample_folder


@dataclass(frozen=True)
class Result:
    given: str
    expected: str
    actual: str

    @property
    def passed(self) -> bool:
        return self.expected == self.actual


@dataclass(frozen=True)
class DemoResult:
    before: str
    after: str
    without_shift: str
    results: list[Result]

    @property
    def passed(self) -> bool:
        return self.before == self.after == self.without_shift and all(result.passed for result in self.results)


def run_demo(data: Path | None, say: Callable[[str], None] = print) -> DemoResult:
    # Not in the system's temporary folder: with the full data this needs about 1 GB.
    with tempfile.TemporaryDirectory(prefix="clinical-demo-", dir=Path.cwd(), ignore_cleanup_errors=True) as temporary:
        work = Path(temporary)
        key = work / "key" / "id_key"
        say("1. The data as it is")
        if data is None:
            data = sample_folder().write(work / "sample")
        before = run(data, work / "clean", key)
        say(f"   Answer: {before.answer.text}\n")

        say("2. The same data with invented bad rows added")
        copy = work / "copy"
        copy.mkdir()
        for path in data.glob("*.csv"):
            shutil.copyfile(path, copy / path.name)
        ids = _add_bad_rows(copy)
        after = run(copy, work / "bad", key)
        results = [*_check_rows(work / "bad", key, ids), *_check_questions(work / "bad", key.parent), _check_gate(work)]
        for number, result in enumerate(results, 1):
            say(
                f"   {'PASS' if result.passed else 'FAIL'}  {number}. {result.given}\n"
                f"            expected: {result.expected}\n            actual:   {result.actual}"
            )
        say(f"   Answer: {after.answer.text}\n")

        say("3. The original data again, without moving any dates")
        plain = run(data, work / "unshifted", key, shift=False)
        say(f"   Answer: {plain.answer.text}\n")
        return DemoResult(before.answer.text, after.answer.text, plain.answer.text, results)


# Each invented patient would change the answer if their bad row were accepted.


def _add_bad_rows(folder: Path) -> dict[str, str]:
    bad = Folder()

    def almost(name: int, drug: str = "2016-03-01") -> str:
        """An adult with diabetes and metformin, who only needs a high HbA1c to be counted."""
        patient = bad.patient(name)
        bad.diagnosis(patient)
        bad.drug(patient, drug)
        return patient

    ids = {
        "percent": almost(9001),
        "text": almost(9002),
        "clash": almost(9003),
        "stop": bad.patient(9004),
        "convert": bad.patient(9005),
        "hidden": bad.patient(9006),
        "picture": bad.patient(9010),
        "single": bad.patient(9007),
        "date": bad.patient(9008),
        "stranger": "00000000-0000-4000-8000-000000009999",
    }
    bad.lab(ids["convert"], value="48", unit="mmol/mol")
    bad.lab(ids["percent"], value="48", unit="%")
    for value in ("abc", "", "NaN"):
        bad.lab(ids["text"], value=value)
    bad.diagnosis(ids["date"])
    bad.drug(ids["date"], "2019-02-30")
    bad.lab(ids["date"], "2020-01-01")
    bad.drug(ids["stop"], "2016-03-01", code="314076", text="lisinopril 10 MG Oral Tablet", STOP="2016-01-01T09:00:00Z")
    bad.diagnosis(ids["stranger"])
    bad.drug(ids["stranger"])
    bad.lab(ids["stranger"])
    bad.patient(9003, birth="1999-09-09")
    bad.lab(ids["clash"])
    bad.lab(
        ids["hidden"],
        value="Testfirst9006 Testlast9006, SSN 000-00-9006, seen 2016-09-01",
        unit="",
        code="note",
        text="Free text note",
        kind="text",
    )
    picture = "iVBORw0KGgo" + "A" * 400  # how a PNG image looks when it is stored as text
    bad.lab(ids["picture"], value=picture, unit="", code="scan", text="Scanned heart trace", kind="text")
    bad.diagnosis(ids["single"], code="999999999", text="Invented condition only one patient has")
    bad.append_to(folder)
    return ids


def _check_rows(out: Path, key: Path, ids: dict[str, str]) -> list[Result]:
    secret = load_key(key)

    def rules(log: str, who: str) -> str:
        """The rules that were logged for one patient, looked up by made-up ID as an operator would."""
        found = duckdb.execute(
            "SELECT DISTINCT rule FROM read_csv(?, all_varchar = true) WHERE patient_id = ? ORDER BY rule",
            [str(out / OWNER_ONLY / f"{log}.csv"), made_up_id(secret, "patient", ids[who])],
        ).fetchall()
        return ", ".join(rule for (rule,) in found) or "nothing logged"

    def stored(who: str, columns: str, table: str) -> str:
        with open_store(out) as db:
            rows = db.execute(
                f"SELECT {columns} FROM {table} WHERE patient_id = ?", [made_up_id(secret, "patient", ids[who])]
            ).fetchall()
        return "; ".join(" ".join(str(cell) for cell in row) for row in rows) or "nothing stored"

    return [
        Result(
            "HbA1c of 48 mmol/mol",
            "stored as 6.5 %",
            f"stored as {stored('convert', 'round(value_num, 1), unit', 'observations')}",
        ),
        Result("HbA1c of 48 %", "rejected: IMPLAUSIBLE_VALUE", f"rejected: {rules('rejects', 'percent')}"),
        Result(
            "HbA1c of 'abc', blank and 'NaN'",
            "rejected: MISSING_VALUE, NOT_A_NUMBER",
            f"rejected: {rules('rejects', 'text')}",
        ),
        Result("Metformin started on 2019-02-30", "rejected: IMPOSSIBLE_DATE", f"rejected: {rules('rejects', 'date')}"),
        Result(
            "A drug that stops before it starts",
            "kept, stop date blanked: STOP_DATE_BLANKED",
            f"kept, stop date blanked: {rules('flags', 'stop')}",
        ),
        Result(
            "Records of a patient who is not in patients.csv",
            "rejected: UNKNOWN_PATIENT",
            f"rejected: {rules('rejects', 'stranger')}",
        ),
        Result(
            "One patient ID with two birth dates",
            "rejected with all their records: CONFLICTING_PATIENT, PATIENT_REJECTED",
            f"rejected with all their records: {rules('rejects', 'clash')}",
        ),
        Result(
            "A name, SSN and date typed into a lab note",
            "stored as [removed]",
            f"stored as {stored('hidden', 'value_text', 'observations')}",
        ),
        Result(
            "A picture stored as a lab value",
            "stored as [removed]",
            f"stored as {stored('picture', 'value_text', 'observations')}",
        ),
    ]


def _check_questions(out: Path, private: Path) -> list[Result]:
    one_patient = ask(out, Question(has=("diagnosis 999999999",)))
    nobody = ask(out, Question(has=("diagnosis 999999998",)))

    # With --strict, questions are compared. Without "on a later day" the same question includes a few more people.
    ask(out, RESEARCH_QUESTION, private)
    *others, lab = RESEARCH_QUESTION.has
    nearly_the_same = ask(out, replace(RESEARCH_QUESTION, has=(*others, lab.split(" after ")[0])), private)

    before = _fingerprint(out / STORE_FILE)
    try:
        ask(out, Question(has=(f"diagnosis {DIABETES[0]}'; DROP TABLE patients; --",)))
        injection = "accepted"
    except QuestionError:
        injection = "invalid question"
    unchanged = "store unchanged" if _fingerprint(out / STORE_FILE) == before else "store changed"
    return [
        Result(
            "A question that matches one patient, and one that matches nobody",
            "refused, both with the same words",
            "refused, both with the same words" if one_patient == nobody and nobody.count is None else "told apart",
        ),
        Result(
            "With --strict: a second question that differs from an answered one by a few patients",
            "refused",
            "refused" if nearly_the_same.count is None else "answered",
        ),
        Result("SQL typed into a question", "invalid question, store unchanged", f"{injection}, {unchanged}"),
    ]


def _fingerprint(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _check_gate(work: Path) -> Result:
    """Plant a real-looking identity in a finished store and see whether the release gate notices."""
    planted = work / "planted.duckdb"
    shutil.copyfile(work / "bad" / STORE_FILE, planted)
    with duckdb.connect(str(planted)) as db:
        db.execute("UPDATE observations SET value_text = 'call Testlast9006' WHERE code = 'note'").fetchall()
    finder = IdentityFinder()
    finder.add("name", "Testlast9006")
    try:
        require(check_store(planted, finder))
        actual = "published"
    except ReleaseRefused:
        actual = "release refused"
    return Result("A name planted in the finished database", "release refused", actual)
