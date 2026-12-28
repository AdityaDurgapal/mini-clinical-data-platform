"""Which questions were answered before. Kept beside the secret key, never in the results folder.

Refusing a question that is too close to an earlier one needs the patients behind every answer. Next to
the clean store, that list would show who is in each answer, so it lives with the key instead.
There is one history per dataset and key: running the pipeline again on the same files continues it.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from clinical.config import MAX_SEARCH, MIN_COUNT

Patients = frozenset[str]
Row = dict[int, int]  # part -> how often it is counted

_PRIME = 2**61 - 1


def history_file(private: Path, dataset: str) -> Path:
    return private / f"history-{dataset}.sqlite"


class History:
    """Changes count only when the block that opened the history ends without an error."""

    def __init__(self, log: sqlite3.Connection, path: Path) -> None:
        self._log = log
        self._path = path
        self.set_aside: Path | None = None
        log.execute("CREATE TABLE IF NOT EXISTS answered (patients TEXT UNIQUE)")
        log.execute("CREATE TABLE IF NOT EXISTS questions (asked_at TEXT, question TEXT, outcome TEXT)")
        log.execute("BEGIN IMMEDIATE")  # two questions at once must not miss each other

    def answered(self) -> list[Patients]:
        return [frozenset(json.loads(row[0])) for row in self._log.execute("SELECT patients FROM answered")]

    def start_again(self) -> None:
        """The data owner's decision, never a researcher's. The old history is set aside, not deleted."""
        self.set_aside = self._path.with_name(f"{self._path.stem}-until-{datetime.now(UTC):%Y%m%dT%H%M%S%f}.sqlite")
        shutil.copy2(self._path, self.set_aside)
        self._log.execute("DELETE FROM answered")
        self._log.execute("DELETE FROM questions")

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


@contextmanager
def open_history(private: Path, dataset: str) -> Iterator[History]:
    private.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = history_file(private, dataset)
    path.touch(mode=0o600)
    path.chmod(0o600)  # also when the folder or file was already there with wider permissions
    with closing(sqlite3.connect(path, timeout=30, isolation_level=None)) as log:
        history = History(log, path)
        try:
            yield history
        except BaseException:
            if history.set_aside:
                history.set_aside.unlink(missing_ok=True)
            raise  # closing without COMMIT undoes everything
        log.execute("COMMIT")


def combine_to_few(answers: Sequence[Patients]) -> bool:
    """Can adding and subtracting these counts give the size of a group of 1 to MIN_COUNT - 1 patients?

    Patients who are in exactly the same answers form one part, so each count is a sum of parts and the
    answers are a set of equations. They are solved (Gauss-Jordan elimination) with the largest parts first.
    What is left over for the small parts are the only equations that a small group can be made from.
    """
    marks: dict[str, int] = {}
    for number, ids in enumerate(answers):
        for patient in ids:
            marks[patient] = marks.get(patient, 0) | 1 << number
    count = Counter(marks.values())
    parts = sorted(count, key=lambda mark: (-count[mark], mark))
    sizes = [count[mark] for mark in parts]
    # Rows hold only their non-zero cells. Whole numbers modulo a large prime avoid rounding errors.
    waiting = [{part: 1 for part, mark in enumerate(parts) if mark >> number & 1} for number in range(len(answers))]
    solved: dict[int, Row] = {}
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
    return _small_group_exists({pivot: row for pivot, row in solved.items() if sizes[pivot] < MIN_COUNT}, sizes)


def _small_group_exists(rows: dict[int, Row], sizes: list[int]) -> bool:
    """Search every way to make a small group. The answer is exact, or True when the search gets too long.

    Only one row contains its own pivot part, and a group contains a part once or not at all. So a group is
    a plain sum of the rows whose pivots are in it: no row is subtracted or used twice. The pivots alone must
    also stay under MIN_COUNT patients, which keeps the search short.
    """
    can_change: dict[int, set[int]] = {}  # part -> the rows that contain it
    for pivot, row in rows.items():
        for part in row:
            can_change.setdefault(part, set()).add(pivot)
    # A wrong cell that few rows can change leaves the least to try, so those are looked at first.
    order = sorted(can_change, key=lambda part: len(can_change[part]))
    seen: set[frozenset[int]] = set()
    waiting = [frozenset({pivot}) for pivot in rows]
    while waiting:
        chosen = waiting.pop()
        if chosen in seen:
            continue
        seen.add(chosen)
        if len(seen) > MAX_SEARCH:
            return True  # not proven safe, so not safe
        group = []
        for part in order:
            value = sum(rows[pivot].get(part, 0) for pivot in chosen) % _PRIME
            if value > 1:  # not a group yet: another row has to change this cell
                helpful = can_change[part]
                break
            if value:
                group.append(part)
        else:
            if sum(sizes[part] for part in group) < MIN_COUNT:
                return True
            # A group, but too large: another row has to remove one of its parts.
            helpful = set().union(*(can_change[part] for part in group))
        room = MIN_COUNT - 1 - sum(sizes[pivot] for pivot in chosen)
        waiting += [chosen | {pivot} for pivot in helpful - chosen if sizes[pivot] <= room]
    return False


def _subtract(row: Row, other: Row, times: int) -> None:
    for part, value in other.items():
        left = (row.get(part, 0) - times * value) % _PRIME
        if left:
            row[part] = left
        else:
            row.pop(part, None)
