"""The release gate: attack our own output, and publish only if nothing is found."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import duckdb

from clinical.config import MAX_TEXT, OWNER_ONLY
from clinical.identity import IdentityFinder
from clinical.privacy import MADE_UP_ID
from clinical.publishing import STORE

# The only files that may leave.
RELEASE_FILES = (
    "report.md",
    "manifest.json",
    *(f"{OWNER_ONLY}/{name}" for name in ("clinical.duckdb", "rejects.csv", "flags.csv")),
)
# Text that came from the source. An ordinary name such as "White" is also a race, so other columns are left out.
FREE_TEXT = ("description", "reason", "value_text", "unit")


class ReleaseRefused(Exception):
    """The output failed a check. The message says where, and never repeats what was found."""


@dataclass(frozen=True)
class Check:
    name: str
    problems: list[str]


def check_store(path: Path, finder: IdentityFinder, own: Sequence[tuple[str, str]] = ()) -> list[Check]:
    """Open the finished file as an outsider would and look for anything that should not be there.

    ``own`` lists (made-up ID, detail) for details that are only a leak in that patient's own records.
    """
    with duckdb.connect(str(path), read_only=True) as db:
        return [
            Check("Only approved tables and columns", _unapproved(db)),
            Check("Every ID is a made-up ID", _odd_ids(db)),
            Check(
                "No name, ID number, address, contact detail, date or embedded file inside any text",
                _identity_in_text(db, finder),
            ),
            Check("No ordinary name or home town in that patient's own records", _own_details_in_text(db, finder, own)),
            Check(
                "One unit per lab test",
                [
                    f"test {code}"
                    for (code,) in db.execute(
                        "SELECT code FROM observations WHERE value_num IS NOT NULL GROUP BY code HAVING count(DISTINCT unit) > 1"
                    ).fetchall()
                ],
            ),
        ]


def strangers_in(folder: Path) -> list[str]:
    """Anything that a run does not write, at any depth."""
    found = {path.relative_to(folder).as_posix(): path for path in sorted(folder.rglob("*"))}
    return [name for name, path in found.items() if name not in (RELEASE_FILES if path.is_file() else (OWNER_ONLY,))]


def check_files(folder: Path, finder: IdentityFinder) -> list[Check]:
    """Every file in the folder is either searched or not allowed to be there."""
    strangers = strangers_in(folder)
    problems = []
    for name in RELEASE_FILES:
        path = folder / name
        if not path.exists() or path.suffix == ".duckdb":  # check_store has searched the database
            continue
        with path.open(encoding="utf-8") as lines:
            for number, line in enumerate(lines, 1):
                if found := _kinds(finder, line, dates=False):
                    problems.append(f"{path.name} line {number}: {found}")
    return [
        Check("Only approved files", strangers),
        Check("No name, ID number, address or contact detail in the report and logs", problems),
    ]


def require(checks: Iterable[Check]) -> None:
    failed = [f"{check.name}: {'; '.join(check.problems[:5])}" for check in checks if check.problems]
    if failed:
        raise ReleaseRefused("Nothing was published. " + " | ".join(failed))


def _kinds(finder: IdentityFinder, text: str, dates: bool = True) -> str:
    kinds = {kind for kind, _, _ in finder.find(text, dates=dates)}
    if hidden := finder.find_run_together(text):
        kinds.add(hidden)
    return ", ".join(sorted(kinds))


def _columns(db: duckdb.DuckDBPyConnection) -> list[tuple[str, str, str]]:
    return db.execute("SELECT table_name, column_name, data_type FROM information_schema.columns ORDER BY ALL").fetchall()


def _unapproved(db: duckdb.DuckDBPyConnection) -> list[str]:
    approved = {(table, column) for table, columns in STORE.items() for column in columns}
    return [f"{table}.{column}" for table, column, _ in _columns(db) if (table, column) not in approved]


def _odd_ids(db: duckdb.DuckDBPyConnection) -> list[str]:
    problems = []
    for table, column, _ in _columns(db):
        if column.endswith("_id"):
            blank = "OR patient_id IS NULL" if column == "patient_id" else ""
            query = f'SELECT count(*) FROM "{table}" WHERE NOT regexp_full_match("{column}", ?) {blank}'
            if db.execute(query, [MADE_UP_ID]).fetchall()[0][0]:
                problems.append(f"{table}.{column}")
    return problems


def _identity_in_text(db: duckdb.DuckDBPyConnection, finder: IdentityFinder) -> list[str]:
    problems = []
    for table, column, kind in _columns(db):
        if column.endswith("_id") or not kind.startswith("VARCHAR"):
            continue
        for (text,) in db.execute(f'SELECT DISTINCT "{column}"::VARCHAR FROM "{table}" WHERE "{column}" IS NOT NULL').fetchall():
            found = "too long to be searched" if len(text) > MAX_TEXT else _kinds(finder, text)
            if found:
                problems.append(f"{table}.{column}: {found}")
                break
    return problems


def _own_details_in_text(db: duckdb.DuckDBPyConnection, finder: IdentityFinder, own: Sequence[tuple[str, str]]) -> list[str]:
    if not own:
        return []
    db.execute(
        "CREATE TEMP TABLE own_details AS SELECT unnest(?::VARCHAR[]) AS patient_id, unnest(?::VARCHAR[]) AS detail",
        [[patient for patient, _ in own], [detail for _, detail in own]],
    ).fetchall()
    problems = []
    for table, column, _ in _columns(db):
        if table in STORE and column in FREE_TEXT:
            # The database narrows it down by first word; the finder then compares whole words.
            pairs = db.execute(f"""SELECT DISTINCT t."{column}", o.detail FROM "{table}" t JOIN own_details o USING (patient_id)
                WHERE contains(lower(t."{column}"), split_part(o.detail, ' ', 1))""").fetchall()
            if any(finder.find(text, own=[detail], dates=False) for text, detail in pairs):
                problems.append(f"{table}.{column}")
    db.execute("DROP TABLE own_details").fetchall()
    return problems


def count_unique_people(path: Path) -> tuple[int, int]:
    """How many patients are the only one with their sex, race, ethnicity, state and ten-year age group."""
    with duckdb.connect(str(path), read_only=True) as db:
        return db.execute("""
            SELECT coalesce(sum(n) FILTER (n = 1), 0)::INTEGER, coalesce(sum(n), 0)::INTEGER
            FROM (SELECT count(*) AS n FROM patients GROUP BY sex, race, ethnicity, state, age // 10)""").fetchall()[0]
