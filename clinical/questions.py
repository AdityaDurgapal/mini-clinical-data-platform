"""Answer questions with a count, or refuse. Nothing here can return a record.

A question is a list of conditions a patient must meet ("has") and must not meet ("without"):

    diagnosis 44054006
    drug metformin first age >= 18
    lab 4548-4 > 5.7 % after drug metformin
    lab 4548-4 < 7 % after drug metformin within 365 days
    sex F

The words are parsed strictly and values are passed to the database as parameters, so a condition
cannot contain SQL.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

from clinical.config import EVENTS, MIN_COUNT, TOP_AGE

STORE_FILE = "clinical.duckdb"
QUERY_LOG = "query_log.sqlite"

BREAKDOWNS = {
    "sex": "sex",
    "race": "race",
    "ethnicity": "ethnicity",
    "state": "state",
    "age": f"CASE WHEN age >= {TOP_AGE} THEN '{TOP_AGE}+' ELSE (age // 10 * 10) || '-' || (age // 10 * 10 + 9) END",
}
# One message for every refusal: 0, 9 and "too close to an earlier question" must look the same.
REFUSAL = f"Refused: fewer than {MIN_COUNT} patients, or too close to an earlier question."


class QuestionError(ValueError):
    """The question is not valid. The message tells the researcher how to correct it."""


@dataclass(frozen=True)
class Question:
    has: tuple[str, ...] = ()
    without: tuple[str, ...] = ()
    by: str | None = None


# Adults at their first metformin start, with type 2 diabetes, and an HbA1c above 5.7% on a later day.
RESEARCH_QUESTION = Question(
    has=(
        "diagnosis 44054006",
        "drug metformin first age >= 18",
        "lab 4548-4 > 5.7 % after drug metformin",
    )
)


@dataclass(frozen=True)
class Answer:
    count: int | None
    groups: dict[str, int | None] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return REFUSAL if self.count is None else f"{self.count} patients"


# Reading a condition

_KIND = "|".join(EVENTS)
_THING = rf"(?:{_KIND})\s+(?:[\w.\-/ ]+?)"
_NUMBER = r"-?\d{1,9}(?:\.\d{1,9})?"
_EVENT = re.compile(
    rf"""(?P<kind>{_KIND})\s+(?P<name>[\w.\-/ ]+?)
    (?:\s*(?P<op>>=|<=|>|<)\s*(?P<value>{_NUMBER})(?:\s*(?P<unit>(?!(?:first|age|after|before|within)\b)\S+))?
      |\s+is\s+"(?P<text>[^"]{{1,200}})")?
    (?P<first>\s+first)?
    (?:\s+age\s*(?P<age_op>>=|<=|>|<)\s*(?P<age>\d{{1,3}}))?
    (?:\s+(?P<order>after|before)\s+(?P<anchor>{_THING})(?:\s+within\s+(?P<days>\d{{1,5}})\s+days)?)?""",
    re.IGNORECASE | re.VERBOSE,
)
_PERSON = re.compile(r"(?P<field>sex|race|ethnicity|state)\s+(?P<value>[\w \-]{1,60})", re.IGNORECASE)
_PERSON_AGE = re.compile(r"age\s*(?P<op>>=|<=|>|<)\s*(?P<age>\d{1,3})", re.IGNORECASE)

Sql = tuple[str, list[Any]]


def _matching(kind: str, name: str) -> Sql:
    """Which records are about this diagnosis, drug or test."""
    name = " ".join(name.lower().split())
    if kind == "drug" and not name.isdigit():
        return "list_contains(ingredients, ?)", [name]
    if " " in name:
        raise QuestionError(f"A {kind} is written as its code, for example: diagnosis 44054006. Use 'codes' to look one up")
    return "lower(code) = ?", [name]


def _age_test(op: str, age: int) -> Sql:
    # Ages from TOP_AGE up are stored as one group, so a question must not try to split it.
    if age > TOP_AGE or (age == TOP_AGE and op in (">", "<=")):
        raise QuestionError(f"Ages of {TOP_AGE} and over are one group; ask for age >= {TOP_AGE} or age < {TOP_AGE}")
    return f"age {op} ?", [age]


def _patients_meeting(db: duckdb.DuckDBPyConnection, condition: str) -> Sql:
    """Turn one condition into a query for patient IDs."""
    condition = " ".join(condition.split())
    if match := _PERSON_AGE.fullmatch(condition):
        test, values = _age_test(match["op"], int(match["age"]))
        return f"SELECT patient_id FROM patients WHERE {test}", values
    if match := _PERSON.fullmatch(condition):
        return f"SELECT patient_id FROM patients WHERE lower({match['field'].lower()}) = lower(?)", [match["value"]]
    match = _EVENT.fullmatch(condition)
    if not match:
        raise QuestionError(
            "Not understood. Examples: 'diagnosis 44054006', 'drug metformin first age >= 18', "
            "'lab 4548-4 > 5.7 % after drug metformin within 365 days', 'sex F'"
        )

    kind = match["kind"].lower()
    records, record_values = _matching(kind, match["name"])
    lab_columns = ", value_num, value_text" if kind == "lab" else ""
    source = f"SELECT patient_id, date, age{lab_columns} FROM {EVENTS[kind]} WHERE {records}"
    if match["first"]:  # the first record of all, before any other test is applied
        source += " QUALIFY dense_rank() OVER (PARTITION BY patient_id ORDER BY date) = 1"

    tests: list[str] = []
    test_values: list[Any] = []
    if (match["op"] or match["text"]) and kind != "lab":
        raise QuestionError("Only a lab can be compared with a value")
    if match["op"]:
        _check_unit(db, match["name"], match["unit"])
        tests.append(f"value_num {match['op']} ?")
        test_values.append(float(match["value"]))
    if match["text"]:
        tests.append("lower(value_text) = lower(?)")
        test_values.append(match["text"])
    if match["age"]:
        test, more = _age_test(match["age_op"], int(match["age"]))
        tests.append(test)
        test_values += more

    anchor_values: list[Any] = []
    if match["order"]:
        anchor_kind, anchor_name = match["anchor"].lower().split(maxsplit=1)
        anchor, anchor_values = _matching(anchor_kind, anchor_name)
        source = f"""SELECT r.*, a.start FROM ({source}) r JOIN (SELECT patient_id, min(date) AS start
            FROM {EVENTS[anchor_kind]} WHERE {anchor} GROUP BY patient_id) a USING (patient_id)"""
        days = "date - start" if match["order"].lower() == "after" else "start - date"
        tests.append(f"{days} > 0")  # a later or earlier calendar day; the same day is neither
        if match["days"]:
            tests.append(f"{days} <= ?")
            test_values.append(int(match["days"]))
    where = f" WHERE {' AND '.join(tests)}" if tests else ""
    return f"SELECT patient_id FROM ({source}){where}", [*record_values, *anchor_values, *test_values]


def _check_unit(db: duckdb.DuckDBPyConnection, code: str, unit: str | None) -> None:
    stored = db.execute(
        "SELECT any_value(unit) FROM observations WHERE lower(code) = lower(?) AND value_num IS NOT NULL",
        [code.strip()],
    ).fetchall()[0][0]
    if unit is None:
        raise QuestionError("A lab value needs its unit, for example: lab 4548-4 > 5.7 %")
    if stored and stored.lower() != unit.lower():
        raise QuestionError(f"Test {code.strip()} is stored in {stored}")


# Answering


def open_store(folder: Path) -> duckdb.DuckDBPyConnection:
    path = folder / STORE_FILE
    if not path.is_file():
        raise QuestionError(f"There is no {STORE_FILE} in that folder. Run the pipeline first")
    return duckdb.connect(str(path), read_only=True, config={"enable_external_access": "false"})


def ask(folder: Path, question: Question) -> Answer:
    """Count distinct patients. The answer is recorded, because later questions are compared with it."""
    if not question.has and not question.without:
        raise QuestionError("Give at least one condition")
    if question.by and question.by not in BREAKDOWNS:
        raise QuestionError(f"A breakdown is one of: {', '.join(BREAKDOWNS)}")

    with open_store(folder) as db:
        parts, values = ["SELECT patient_id FROM patients"], []
        for joiner, conditions in (("INTERSECT", question.has), ("EXCEPT", question.without)):
            for condition in conditions:
                sql, more = _patients_meeting(db, condition)
                parts.append(f"{joiner} ({sql})")
                values += more
        # Built left to right, so each step applies to the result of the steps before it.
        sql = parts[0]
        for part in parts[1:]:
            sql = f"({sql}) {part}"
        found = _ids(db, sql, values)
        everyone = _ids(db, "SELECT patient_id FROM patients", [])
        groups = _split(db, found, question.by) if question.by else {}

    with closing(sqlite3.connect(folder / QUERY_LOG, timeout=30, isolation_level=None)) as log:
        log.execute("CREATE TABLE IF NOT EXISTS answered (patients TEXT UNIQUE)")
        log.execute("CREATE TABLE IF NOT EXISTS questions (asked_at TEXT, question TEXT, outcome TEXT)")
        log.execute("BEGIN IMMEDIATE")  # two questions at once must not miss each other
        # The total number of patients is public, so it counts as already answered.
        known = [everyone, *(frozenset(json.loads(row[0])) for row in log.execute("SELECT patients FROM answered"))]
        answer, revealed = _decide(found, groups, known)
        log.executemany("INSERT OR IGNORE INTO answered VALUES (?)", [(json.dumps(sorted(ids)),) for ids in revealed])
        log.execute(
            "INSERT INTO questions VALUES (?, ?, ?)",
            (
                datetime.now(UTC).isoformat(timespec="seconds"),
                json.dumps({"has": question.has, "without": question.without, "by": question.by}),
                "refused" if answer.count is None else "answered",
            ),
        )
        log.execute("COMMIT")
    return answer


def _ids(db: duckdb.DuckDBPyConnection, sql: str, values: list[Any]) -> frozenset[str]:
    return frozenset(row[0] for row in db.execute(sql, values).fetchall())


def _split(db: duckdb.DuckDBPyConnection, found: frozenset[str], by: str) -> dict[str, frozenset[str]]:
    """Every group that exists in the store, including empty ones: a missing group would mean zero."""
    groups: dict[str, set[str]] = {}
    for patient, group in db.execute(f"SELECT patient_id, coalesce({BREAKDOWNS[by]}, 'unknown') FROM patients").fetchall():
        groups.setdefault(group, set())
        if patient in found:
            groups[group].add(patient)
    return {name: frozenset(groups[name]) for name in sorted(groups)}


def _safe(ids: frozenset[str], known: list[frozenset[str]]) -> bool:
    """At least MIN_COUNT patients, and not within MIN_COUNT of an earlier answer without being equal to it."""
    return len(ids) >= MIN_COUNT and all(not 0 < len(ids ^ earlier) < MIN_COUNT for earlier in known)


def _decide(
    found: frozenset[str], groups: dict[str, frozenset[str]], known: list[frozenset[str]]
) -> tuple[Answer, list[frozenset[str]]]:
    """Return the answer and every patient set that it reveals."""
    if not _safe(found, known):
        return Answer(None, dict.fromkeys(groups)), []
    if not groups:
        return Answer(len(found)), [found]

    # Groups do not overlap, so they only need comparing with earlier answers and the total.
    shown = {name: ids for name, ids in groups.items() if _safe(ids, [*known, found])}
    while len(shown) < len(groups):
        # Total minus the shown groups gives away the hidden ones together. Hide more until that is safe too.
        rest = found.difference(*shown.values())
        if not shown or (len(groups) - len(shown) > 1 and _safe(rest, known)):
            break
        del shown[min(shown, key=lambda name: len(shown[name]))]
    revealed = [found, *shown.values()]
    if len(shown) < len(groups):
        revealed.append(found.difference(*shown.values()))
    return Answer(len(found), {name: len(ids) if name in shown else None for name, ids in groups.items()}), revealed


def find_codes(folder: Path, words: str) -> list[tuple[str, str, str]]:
    """Look up codes by description. Only ones that enough patients have, and without saying how many."""
    with open_store(folder) as db:
        found = []
        for kind, table in EVENTS.items():
            found += [
                (kind, code, text)
                for code, text in db.execute(
                    f"""
                SELECT code, any_value(description) FROM {table} WHERE contains(lower(description), lower(?))
                GROUP BY code HAVING count(DISTINCT patient_id) >= ? ORDER BY code""",
                    [words, MIN_COUNT],
                ).fetchall()
            ]
        return found
