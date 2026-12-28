"""Answer questions with a count, or refuse. Nothing here can return a record.

A question is a list of conditions a patient must meet ("has") and must not meet ("without"):

    diagnosis 44054006
    drug metformin first age >= 18
    lab 4548-4 > 5.7 % after drug metformin
    lab 4548-4 < 7 % after drug metformin within 365 days
    sex F
    drug metformin or drug insulin

The words are parsed strictly and values are passed to the database as parameters, so a condition
cannot contain SQL.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import duckdb

from clinical.config import EVENTS, MAX_ANSWERS, MIN_COUNT, OWNER_ONLY, TOP_AGE
from clinical.history import History, combine_to_few, open_history
from clinical.privacy import DEFAULT_KEY
from clinical.reference import drug_groups

STORE_FILE = f"{OWNER_ONLY}/clinical.duckdb"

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

_OR = re.compile(rf"\s+or\s+(?=(?:{_KIND}|sex|race|ethnicity|state|age)\b)", re.IGNORECASE)
_ORDER_WORDS = re.compile(r"\b(?:first|age|after|before|within)\b")
NOT_UNDERSTOOD = (
    "Not understood. Examples: 'diagnosis 44054006', 'drug metformin first age >= 18', "
    "'lab 4548-4 > 5.7 % after drug metformin within 365 days', 'sex F'"
)

Sql = tuple[str, list[Any]]


def _matching(kind: str, name: str) -> Sql:
    """Which records are about this diagnosis, drug or test."""
    name = " ".join(name.lower().split())
    if _ORDER_WORDS.search(name):  # "drug metformin within 30 days" has no "after", so "within" would be part of the name
        raise QuestionError(NOT_UNDERSTOOD)
    if kind == "drug" and not name.isdigit():
        return "list_has_any(ingredients, ?)", [drug_groups().get(name, [name])]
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
        raise QuestionError(NOT_UNDERSTOOD)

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


@dataclass(frozen=True)
class _Found:
    """The patients behind a question, before deciding whether they may be counted."""

    dataset: str
    everyone: frozenset[str]
    having: list[list[frozenset[str]]]  # for each condition, the patients of each part between "or"
    lacking: list[list[frozenset[str]]]
    groups: dict[str, frozenset[str]]

    @property
    def patients(self) -> frozenset[str]:
        having = [frozenset().union(*parts) for parts in self.having]
        return self.everyone.intersection(*having).difference(*(ids for parts in self.lacking for ids in parts))

    @property
    def misleading(self) -> bool:
        """A typing error in "without" or beside an "or" matches nobody, and the count would look right but be wrong.
        If a few patients match instead, the count would show how many they are."""
        optional = [*self.lacking, *(parts for parts in self.having if len(parts) > 1)]
        return any(len(ids) < MIN_COUNT for parts in optional for ids in parts)


def ask(folder: Path, question: Question, private: Path | None = None) -> Answer:
    """Count distinct patients. The answer is recorded in the private folder, the one that holds the key,
    because later questions are compared with it."""
    found = _find(folder, question)
    with open_history(private or DEFAULT_KEY.parent, found.dataset) as history:
        return _answer(history, question, found)


def ask_within(history: History, folder: Path, question: Question) -> Answer:
    """The same, as part of something larger that can still fail, such as a release."""
    return _answer(history, question, _find(folder, question))


def _find(folder: Path, question: Question) -> _Found:
    if not question.has and not question.without:
        raise QuestionError("Give at least one condition")
    if question.by and question.by not in BREAKDOWNS:
        raise QuestionError(f"A breakdown is one of: {', '.join(BREAKDOWNS)}")
    with open_store(folder) as db:
        found = _Found(
            db.execute("SELECT dataset FROM settings").fetchall()[0][0],
            _ids(db, "SELECT patient_id FROM patients", []),
            [_parts(db, condition) for condition in question.has],
            [_parts(db, condition) for condition in question.without],
            {},
        )
        return replace(found, groups=_split(db, found.patients, question.by)) if question.by else found


def _answer(history: History, question: Question, found: _Found) -> Answer:
    answered = history.answered()
    if len(answered) >= MAX_ANSWERS and found.patients not in answered:
        raise QuestionError(f"The limit of {MAX_ANSWERS} answers about this data is reached. Ask the data owner")
    if found.misleading:
        answer = Answer(None, dict.fromkeys(found.groups))
        revealed: list[frozenset[str]] = []
    else:
        # The total number of patients is public, so it counts as already answered.
        answer, revealed = _decide(found.patients, found.groups, [found.everyone, *answered])
    history.record(
        {
            "has": _loggable(question.has, found.having),
            "without": _loggable(question.without, found.lacking),
            "by": question.by,
        },
        revealed,
    )
    return answer


def _parts(db: duckdb.DuckDBPyConnection, condition: str) -> list[frozenset[str]]:
    return [_ids(db, *_patients_meeting(db, part)) for part in _OR.split(condition)]


def _loggable(conditions: tuple[str, ...], matches: list[list[frozenset[str]]]) -> list[str]:
    """A condition that matches someone holds only words from the clean store. Any other could hold a typed name."""
    return [text if all(parts) else "[matched nobody]" for text, parts in zip(conditions, matches, strict=True)]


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


def _gives_away(known: list[frozenset[str]], revealed: list[frozenset[str]]) -> bool:
    new = [ids for ids in revealed if ids not in known]
    return bool(new) and combine_to_few([*known, *new])


def _decide(
    found: frozenset[str], groups: dict[str, frozenset[str]], known: list[frozenset[str]]
) -> tuple[Answer, list[frozenset[str]]]:
    """Return the answer and every patient set that it reveals."""
    refused = Answer(None, dict.fromkeys(groups))
    if not _safe(found, known):
        return refused, []
    if not groups:
        return (refused, []) if _gives_away(known, [found]) else (Answer(len(found)), [found])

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
    if _gives_away(known, revealed):
        return refused, []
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
