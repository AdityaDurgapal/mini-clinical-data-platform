"""The whole run, in order: read, clean, replace identities, write, attack the result, publish."""

from __future__ import annotations

import json
import shutil
import tempfile
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import duckdb

from clinical import __version__
from clinical.cleaning import Cleaner, blank_counts
from clinical.config import FILES, MAX_SHIFT_DAYS, MIN_COUNT, TOP_AGE
from clinical.identity import IdentityFinder
from clinical.privacy import DEFAULT_KEY, build_id_tables, load_key
from clinical.publishing import write_log, write_store
from clinical.questions import RESEARCH_QUESTION, STORE_FILE, Answer, ask
from clinical.reading import InputError, load_folder
from clinical.release import check_files, check_store, count_unique_people, require
from clinical.report import Facts, Tally, collect_facts, write_report

MEMORY_LIMIT = "2GB"


@dataclass
class RunResult:
    tallies: list[Tally]
    answer: Answer
    seconds: float


def run(data: Path, out: Path, key_path: Path = DEFAULT_KEY, as_of: str | None = None, shift: bool = True) -> RunResult:
    """Build everything in a temporary folder; move it to ``out`` only after every check has passed."""
    started = time.perf_counter()
    as_of = as_of or date.today().isoformat()
    _check_folders(data, out, key_path)
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".building-", dir=out))
    try:
        new = work / "release"
        new.mkdir()
        facts, finder = _build(data, work, new, key_path, as_of, shift)

        checks = check_store(new / STORE_FILE, finder)
        require(checks)
        answer = ask(new, RESEARCH_QUESTION)
        write_report(new / "report.md", facts, checks, count_unique_people(new / STORE_FILE), answer)
        _write_manifest(new / "manifest.json", facts, shift)
        require([check_files([p for p in new.iterdir() if p.suffix in (".md", ".json", ".csv")], finder)])
        _publish(new, out)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return RunResult(facts.tallies, answer, time.perf_counter() - started)


def _check_folders(data: Path, out: Path, key_path: Path) -> None:
    if key_path.resolve().is_relative_to(out.resolve()):
        raise InputError("The secret key must not be inside the output folder")
    if out.resolve() == data.resolve():
        raise InputError("The output folder must not be the data folder")


def _build(data: Path, work: Path, new: Path, key_path: Path, as_of: str, shift: bool) -> tuple[Facts, IdentityFinder]:
    """Everything that touches real identities happens here, in a database that is deleted afterwards."""
    with duckdb.connect(str(work / "raw.duckdb")) as db:
        db.execute(f"SET memory_limit = '{MEMORY_LIMIT}'").fetchall()
        sources = load_folder(db, data, work)
        blanks = blank_counts(db, sources)

        cleaner = Cleaner(db, sources, as_of)
        cleaner.run()
        finder = IdentityFinder()
        for person in db.execute("SELECT * FROM known_people").fetchall():
            finder.add_person(*person)
        cleaner.remove_identity_from_text(finder)
        cleaner.name_drugs()

        build_id_tables(db, load_key(key_path), shift)
        write_store(db, new / STORE_FILE)
        write_log(db, "rejects", new / "rejects.csv")
        write_log(db, "flags", new / "flags.csv")
        return collect_facts(db, sources, blanks, as_of), finder


def _write_manifest(path: Path, facts: Facts, shift: bool) -> None:
    """What is needed to repeat this run. File names only: a full path can contain a person's name."""
    path.write_text(
        json.dumps(
            {
                "version": __version__,
                "run_on": date.today().isoformat(),
                "as_of": facts.as_of,
                "settings": {
                    "min_count": MIN_COUNT,
                    "top_age": TOP_AGE,
                    "max_shift_days": MAX_SHIFT_DAYS,
                    "dates_shifted": shift,
                },
                "inputs": {
                    f"{name}.csv": {"sha256": facts.sources[name].sha256, "rows": facts.sources[name].rows} for name in FILES
                },
                "rows": {
                    t.file: {"read": t.read, "loaded": t.loaded, "repeats": t.repeats, "rejected": t.rejected}
                    for t in facts.tallies
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _publish(new: Path, out: Path) -> None:
    try:
        # The store first: if it is in use, nothing has been replaced yet.
        for name in sorted((p.name for p in new.iterdir()), key=lambda name: name != STORE_FILE):
            (new / name).replace(out / name)
    except PermissionError as error:
        raise InputError("The old results are in use. Stop the running API and try again") from error
