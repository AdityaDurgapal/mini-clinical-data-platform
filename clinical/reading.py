"""Read the four CSV files as text. Every line is either loaded or logged; none is skipped.

Python checks the structure of each line, because a database's own CSV reader
cannot restart cleanly after a broken quote. DuckDB then loads the good lines.
"""

from __future__ import annotations

import csv
import hashlib
import io
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

import duckdb

from clinical.config import COLUMNS, FILES

# A quoted value may run over a few lines. Past this, treat the quote as broken.
_MAX_LINES_PER_ROW = 20


class InputError(Exception):
    """The data folder cannot be used. The message is written for the person running the pipeline."""


@dataclass
class SourceFile:
    name: str
    header: list[str] = field(default_factory=list)
    rows: int = 0
    bad_lines: list[tuple[int, str]] = field(default_factory=list)  # (line number, rule)
    sha256: str = ""

    @property
    def unexpected_columns(self) -> list[str]:
        return [c for c in self.header if c not in COLUMNS[self.name]]


def load_folder(db: duckdb.DuckDBPyConnection, folder: Path, work: Path) -> dict[str, SourceFile]:
    """Load each file into a table called <name>_raw, with its line numbers."""
    if not folder.is_dir():
        raise InputError(f"The data folder does not exist: {folder}")
    missing = [f"{name}.csv" for name in FILES if not (folder / f"{name}.csv").is_file()]
    if missing:
        raise InputError(f"The data folder has no {', '.join(missing)}")
    return {name: _load_file(db, folder / f"{name}.csv", name, work) for name in FILES}


def _load_file(db: duckdb.DuckDBPyConnection, path: Path, name: str, work: Path) -> SourceFile:
    checked = work / f"{name}.checked.csv"
    source = SourceFile(name)
    digest = hashlib.sha256()
    with path.open("rb") as raw, checked.open("wb") as good:
        first = raw.readline()
        digest.update(first)
        source.header = _parse_header(first, name)
        _check_lines(raw, good, source, digest)
    source.sha256 = digest.hexdigest()

    columns = ", ".join(f"{_quoted(c)}: 'VARCHAR'" for c in source.header)
    db.execute(
        f"""CREATE TABLE {name}_raw AS SELECT * FROM read_csv(?, header = false, auto_detect = false, delim = ',',
            quote = '"', escape = '"', max_line_size = 100000000, columns = {{'line': 'BIGINT', {columns}}})""",
        [str(checked)],
    ).fetchall()
    checked.unlink()
    for column in COLUMNS[name]:
        if column not in source.header:
            db.execute(f"ALTER TABLE {name}_raw ADD COLUMN {column} VARCHAR").fetchall()
    return source


def _quoted(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _parse_header(line: bytes, name: str) -> list[str]:
    """Accept any column order, letter case, line ending and a byte-order mark."""
    text = line.decode("utf-8-sig", errors="replace").strip()
    if not text:
        raise InputError(f"{name}.csv is empty; it needs at least a header row")
    header = [c.strip().upper() for c in next(csv.reader([text]))]
    missing = [c for c, column in COLUMNS[name].items() if column.required and c not in header]
    if missing:
        raise InputError(f"{name}.csv has no column {', '.join(missing)}")
    if len(set(header)) != len(header) or "LINE" in header or "" in header:
        raise InputError(f"{name}.csv has a blank, repeated or reserved column name")
    return header


def _check_lines(raw: BinaryIO, good: BinaryIO, source: SourceFile, digest: hashlib._Hash) -> None:
    """Copy well-formed lines to ``good`` with their line number, and log the others."""
    commas = len(source.header) - 1
    waiting: list[bytes] = []  # lines read ahead while looking for a closing quote
    number = 1

    def next_line() -> bytes:
        if waiting:
            return waiting.pop(0)
        line = raw.readline()
        digest.update(line)
        return line

    while line := next_line():
        number += 1
        content = line.rstrip(b"\r\n")
        if not content:
            continue
        source.rows += 1
        if b'"' not in content:
            if content.count(b",") != commas:
                source.bad_lines.append((number, "WRONG_COLUMN_COUNT"))
            elif not _is_text(content):
                source.bad_lines.append((number, "BAD_ENCODING"))
            else:
                good.write(b"%d,%s\n" % (number, content))
            continue

        # Slow path, only for lines with quotes: read ahead until the quotes close.
        lines = [line]
        values, problem = _parse_quoted(lines, commas + 1)
        while problem == "BROKEN_QUOTE" and len(lines) < _MAX_LINES_PER_ROW and (following := next_line()):
            lines.append(following)
            values, problem = _parse_quoted(lines, commas + 1)
        if problem:
            waiting[:0] = lines[1:]
            _, problem = _parse_quoted(lines[:1], commas + 1)
            source.bad_lines.append((number, problem or "BROKEN_QUOTE"))
            continue
        buffer = io.StringIO()
        csv.writer(buffer, lineterminator="\n").writerow([number, *values])
        good.write(buffer.getvalue().encode("utf-8"))
        number += len(lines) - 1


def _is_text(content: bytes) -> bool:
    if b"\0" in content:
        return False
    if content.isascii():
        return True
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _parse_quoted(lines: list[bytes], width: int) -> tuple[list[str], str | None]:
    """Return (values, None), or ([], the rule that was broken)."""
    joined = b"".join(lines).rstrip(b"\r\n")
    if not _is_text(joined):
        return [], "BAD_ENCODING"
    try:
        rows = list(csv.reader(_lines_of(joined.decode("utf-8")), strict=True))
    except csv.Error:
        return [], "BROKEN_QUOTE"
    if len(rows) != 1:
        return [], "BROKEN_QUOTE"
    return (rows[0], None) if len(rows[0]) == width else ([], "WRONG_COLUMN_COUNT")


def _lines_of(text: str) -> Iterator[str]:
    yield from io.StringIO(text, newline="")
