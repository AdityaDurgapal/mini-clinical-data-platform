"""Which questions were answered before. Kept beside the secret key, never in the results folder.

Refusing a question that is too close to an earlier one needs the patients behind every answer. Next to
the clean store, that list would show who is in each answer, so it lives with the key instead.
There is one history per dataset and key: running the pipeline again on the same files continues it.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from clinical.config import MIN_COUNT

Patients = frozenset[str]

_PRIME = 2**61 - 1


def history_file(private: Path, dataset: str) -> Path:
    return private / f"history-{dataset}.sqlite"


def start_new_history(private: Path, dataset: str) -> None:
    """The data owner's decision, never a researcher's. The old history is set aside, not deleted."""
    path = history_file(private, dataset)
    if path.exists():
        path.rename(path.with_name(f"{path.stem}-until-{datetime.now(UTC):%Y%m%dT%H%M%S%f}.sqlite"))


class History:
    def __init__(self, log: sqlite3.Connection) -> None:
        self._log = log
        log.execute("CREATE TABLE IF NOT EXISTS answered (patients TEXT UNIQUE)")
        log.execute("CREATE TABLE IF NOT EXISTS questions (asked_at TEXT, question TEXT, outcome TEXT)")
        log.execute("BEGIN IMMEDIATE")  # two questions at once must not miss each other

    def answered(self) -> list[Patients]:
        return [frozenset(json.loads(row[0])) for row in self._log.execute("SELECT patients FROM answered")]

    def record(self, question: dict[str, object], revealed: Sequence[Patients]) -> None:
        self._log.executemany("INSERT OR IGNORE INTO answered VALUES (?)", [(json.dumps(sorted(ids)),) for ids in revealed])
        self._log.execute(
            "INSERT INTO questions VALUES (?, ?, ?)",
            (
                datetime.now(UTC).isoformat(timespec="seconds"),
                json.dumps(question),
                "answered" if revealed else "refused",
            ),
        )
        self._log.execute("COMMIT")


@contextmanager
def open_history(private: Path, dataset: str) -> Iterator[History]:
    private.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(history_file(private, dataset), timeout=30, isolation_level=None)) as log:
        yield History(log)


def combine_to_few(answers: Sequence[Patients]) -> bool:
    """Can adding and subtracting these counts give the size of a group of 1 to MIN_COUNT - 1 patients?

    Patients who are in exactly the same answers form one part. Each count is then a sum of parts, so the
    answers are a set of equations. Solving them (Gauss-Jordan elimination) shows which parts are given away.
    """
    marks: dict[str, int] = {}
    for number, ids in enumerate(answers):
        for patient in ids:
            marks[patient] = marks.get(patient, 0) | 1 << number
    sizes = Counter(marks.values())
    parts = sorted(sizes, key=lambda mark: (-sizes[mark], mark))
    # Rows hold only their non-zero cells. Whole numbers modulo a large prime avoid rounding errors.
    waiting = [{part: 1 for part, mark in enumerate(parts) if mark >> number & 1} for number in range(len(answers))]
    solved: dict[int, dict[int, int]] = {}
    for row in waiting:
        for pivot in [part for part in row if part in solved]:
            _subtract(row, solved[pivot], row[pivot])
        if not row:
            continue  # this answer already followed from the others
        pivot = min(row)
        inverse = pow(row[pivot], -1, _PRIME)
        row = {part: value * inverse % _PRIME for part, value in row.items()}
        for other in solved.values():
            if pivot in other:
                _subtract(other, row, other[pivot])
        solved[pivot] = row
    return any(set(row.values()) == {1} and sum(sizes[parts[part]] for part in row) < MIN_COUNT for row in solved.values())


def _subtract(row: dict[int, int], other: dict[int, int], times: int) -> None:
    for part, value in other.items():
        left = (row.get(part, 0) - times * value) % _PRIME
        if left:
            row[part] = left
        else:
            row.pop(part, None)
