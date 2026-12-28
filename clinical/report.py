"""Count what every rule did and write report.md. No number in the report is typed by hand."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb

from clinical.config import COLUMNS, FILES, FLAG, MIN_COUNT, RULES, TOP_AGE
from clinical.reading import SourceFile
from clinical.reference import lab_rules, lab_units

if TYPE_CHECKING:
    from clinical.questions import Answer
    from clinical.release import Check


class AccountingError(Exception):
    """Some rows were neither loaded nor logged."""


@dataclass(frozen=True)
class Tally:
    file: str
    read: int
    loaded: int
    repeats: int
    rejected: int


@dataclass
class Facts:
    as_of: str
    dataset: str
    sources: dict[str, SourceFile]
    tallies: list[Tally]
    rule_counts: dict[tuple[str, str], int]  # (rule, file) -> rows
    blanks: list[tuple[str, str, int]]
    unit_changes: list[tuple[Any, ...]]
    unlisted_tests: list[tuple[str, str, int]]
    unit_reviews: list[tuple[str, int]]
    unmapped_drugs: list[tuple[str, int]]
    metformin_names: list[tuple[str, int]]

    @property
    def doubts(self) -> list[str]:
        """Rows that a person should look at, because patients could be missing from a count without them."""
        found = [
            (sum(self.rule_counts.get((rule, file), 0) for file in FILES), what)
            for rule, what in (
                ("IMPLAUSIBLE_VALUE", "lab results were rejected as outside the limits in labs.toml"),
                ("WRONG_UNIT", "lab results were rejected for a unit that cannot be converted"),
                ("UNIT_NEEDS_REVIEW", "lab results were set aside until their unit is added to labs.toml"),
                ("UNMAPPED_DRUG", "prescriptions are for a drug that was not recognised"),
            )
        ]
        return [f"{count:,} {what}" for count, what in found if count]


def collect_facts(
    db: duckdb.DuckDBPyConnection, sources: dict[str, SourceFile], blanks: list[tuple[str, str, int]], as_of: str, dataset: str
) -> Facts:
    def rows(query: str) -> list[tuple[Any, ...]]:
        return db.execute(query).fetchall()

    def drug_names(which: str) -> list[tuple[str, int]]:
        return rows(f"""SELECT coalesce(m.description, '(blank)') AS name, count(*) FROM medications m
            JOIN drugs d ON d.code = m.code AND d.description IS NOT DISTINCT FROM m.description
            WHERE {which} GROUP BY name ORDER BY name""")

    counts = {
        (rule, file): n
        for rule, file, n in rows("""
        SELECT rule, file, count(DISTINCT line) FROM (FROM rejects UNION ALL FROM flags) GROUP BY rule, file""")
    }
    listed = ", ".join(f"'{code}'" for code in lab_units())
    return Facts(
        as_of,
        dataset,
        sources,
        [_tally(db, name, sources[name].rows) for name in FILES],
        counts,
        blanks,
        unit_changes=rows("SELECT * FROM unit_changes ORDER BY n DESC, code, written"),
        unlisted_tests=rows(f"""SELECT code, coalesce(any_value(description), ''), count(*) FROM observations
            WHERE value_num IS NOT NULL AND code NOT IN ({listed}) GROUP BY code ORDER BY code"""),
        unit_reviews=rows("SELECT code, n FROM unit_reviews ORDER BY code"),
        unmapped_drugs=drug_names("d.rule = 'UNMAPPED_DRUG'"),
        metformin_names=drug_names("list_contains(d.ingredients, 'metformin')"),
    )


def _tally(db: duckdb.DuckDBPyConnection, name: str, read: int) -> Tally:
    loaded = db.execute(f"SELECT count(*) FROM {name}").fetchall()[0][0]
    repeats, rejected = db.execute(
        """SELECT count(*) FILTER (rule = 'EXACT_REPEAT'), count(*) FILTER (rule <> 'EXACT_REPEAT')
        FROM rejects WHERE file = ?""",
        [name],
    ).fetchall()[0]
    if read != loaded + repeats + rejected:
        raise AccountingError(f"{name}.csv: {read} rows read, but {loaded} loaded + {repeats} repeats + {rejected} rejected")
    return Tally(name, read, loaded, repeats, rejected)


def _table(header: list[str], rows: Iterable[Iterable[Any]]) -> list[str]:
    def line(cells: Iterable[Any]) -> str:
        return "| " + " | ".join(f"{c:,}" if isinstance(c, int) else str(c).replace("|", "/") for c in cells) + " |"

    return [line(header), "|" + " --- |" * len(header), *(line(row) for row in rows), ""]


def _rough(count: int) -> str:
    """Small counts of a named drug or test could point at one person."""
    return f"{count:,}" if count >= MIN_COUNT else f"under {MIN_COUNT}"


def write_report(path: Path, facts: Facts, checks: list[Check], unique: tuple[int, int], answer: Answer) -> None:
    total = Tally("all files", *(sum(getattr(t, f) for t in facts.tallies) for f in ("read", "loaded", "repeats", "rejected")))
    lines = [
        "# Data quality report",
        "",
        f"Research question: **{answer.text}**",
        "",
        f"Events dated after {facts.as_of} count as in the future.",
        "",
        "## Row accounting",
        "",
        "Every row read is loaded, removed as an exact repeat, or rejected. The run stops if these do not add up.",
        "",
        *_table(
            ["File", "Read", "Loaded", "Exact repeats removed", "Rejected"],
            ([t.file, t.read, t.loaded, t.repeats, t.rejected] for t in [*facts.tallies, total]),
        ),
        "In `owner-only`, `rejects.csv` lists every rejected or removed row and `flags.csv` every row that was kept but "
        "changed or doubtful, with line number, column and rule. Neither contains the original value.",
        "",
    ]

    lines += ["## What could be missing from a count", ""]
    lines += [f"- {doubt}" for doubt in facts.doubts] or ["Nothing: no lab value, unit or drug was left out as unclear."]
    lines += [""]

    lines += ["## Rules", "", "Rows affected in each file, including rules that found nothing.", ""]
    lines += _table(
        ["Rule", "Action", "What it does", "Why", *FILES],
        (
            [f"`{name}`", rule.action, rule.what, rule.why, *(facts.rule_counts.get((name, file), 0) for file in FILES)]
            for name, rule in RULES.items()
        ),
    )
    lines += [f'A row can have several flags. Rows marked "{FLAG}" are loaded.', ""]

    lines += ["## Units", ""]
    if facts.unit_changes:
        lines += _table(
            ["Test", "Name", "Written as", "Really in", "Stored in", "Rows"],
            ([*change[:-1], _rough(change[-1])] for change in facts.unit_changes),
        )
    lines += _table(
        ["Known conversion", "Formula", "Reason"],
        (
            [
                f"{c['from']} to {c['to']}" + (f" ({c['test']} only)" if c["test"] != "any" else ""),
                f"{c['slope']:.6g} x value" + (f" {c['intercept']:+.6g}" if c["intercept"] else ""),
                c["why"],
            ]
            for c in lab_rules()["conversions"]
        ),
    )

    lines += ["## Unfamiliar content", ""]
    lines += _listing(
        "Numeric tests that are not in labs.toml, kept in their most common unit",
        [(f"{code} {name}", n) for code, name, n in facts.unlisted_tests],
    )
    lines += _listing("Of these, tests with results set aside because their unit differs", facts.unit_reviews)
    lines += _listing("Drugs with no known ingredient", facts.unmapped_drugs)
    lines += _listing("Names counted as metformin", facts.metformin_names)
    lines += _listing(
        "Columns we did not expect, dropped unread",
        [(f"{name}.csv: {column}", None) for name in FILES for column in facts.sources[name].unexpected_columns],
    )

    lines += ["## Privacy", ""]
    lines += _table(["Release check", "Result"], ([check.name, "passed"] for check in checks))
    lines += [
        f"The same search covers this report and the logs. {unique[0]:,} of {unique[1]:,} patients are the only one with their "
        f"combination of sex, race, ethnicity, state and ten-year age group (ages {TOP_AGE} and over are one group). "
        "That is why researchers get counts and never records.",
        "",
        "The store is pseudonymised, not anonymous: whoever holds the key and the source files can link them again.",
        "",
    ]
    lines += _table(
        ["Column", "Treatment", "Note"],
        ([f"{name}.{column}", rule.treatment, rule.why] for name in FILES for column, rule in COLUMNS[name].items()),
    )

    lines += ["## Blank cells in the source", ""]
    lines += _table(["Column", "Blank"], ([f"{name}.{column}", count] for name, column, count in facts.blanks))
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def _listing(title: str, items: Sequence[tuple[str, int | None]]) -> list[str]:
    if not items:
        return [f"{title}: none.", ""]
    return [
        f"{title}:",
        "",
        *(f"- {text}" + (f" ({_rough(n)} rows)" if n is not None else "") for text, n in items),
        "",
    ]
