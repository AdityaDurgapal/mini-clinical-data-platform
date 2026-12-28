"""The whole run, in order: read, clean, replace identities, write, attack the result, publish."""

from __future__ import annotations

import hashlib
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
from clinical.config import FILES, MAX_SHIFT_DAYS, MIN_COUNT, OWNER_ONLY, TOP_AGE
from clinical.history import open_history
from clinical.identity import IdentityFinder
from clinical.privacy import DEFAULT_KEY, build_id_tables, dataset_id, load_key
from clinical.publishing import write_log, write_store
from clinical.questions import RESEARCH_QUESTION, STORE_FILE, Answer, ask_within
from clinical.reading import InputError, load_folder
from clinical.release import check_files, check_store, count_unique_people, require, strangers_in
from clinical.report import Facts, Tally, collect_facts, write_report

MEMORY_LIMIT = "2GB"
PREVIOUS = "previous"  # where the old results wait during the swap


@dataclass
class RunResult:
    tallies: list[Tally]
    answer: Answer
    seconds: float
    doubts: list[str]


def run(
    data: Path,
    out: Path,
    key_path: Path = DEFAULT_KEY,
    as_of: str | None = None,
    shift: bool = True,
    new_history: bool = False,
) -> RunResult:
    """Build everything in a temporary folder; swap it with ``out`` only after every check has passed."""
    started = time.perf_counter()
    as_of = as_of or date.today().isoformat()
    _restore_after_a_crash(out)
    _check_folders(data, out, key_path)
    work = _work_folder(out)
    try:
        new = work / "release"
        new.mkdir()
        (new / OWNER_ONLY).mkdir(mode=0o700)
        facts, finder, own = _build(data, work, new, key_path, as_of, shift)

        checks = check_store(new / STORE_FILE, finder, own)
        require(checks)
        # The history changes only if the release goes out. Until then, questions to the old results wait.
        with open_history(key_path.parent, facts.dataset) as history:
            if new_history:
                history.start_again()
            answer = ask_within(history, new, RESEARCH_QUESTION)
            write_report(new / "report.md", facts, checks, count_unique_people(new / STORE_FILE), answer)
            _write_manifest(new / "manifest.json", facts, shift)
            require(check_files(new, finder))
            _publish(new, out, work / PREVIOUS)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return RunResult(facts.tallies, answer, time.perf_counter() - started, facts.doubts)


def _check_folders(data: Path, out: Path, key_path: Path) -> None:
    if key_path.resolve().is_relative_to(out.resolve()):
        raise InputError("The secret key must not be inside the output folder")
    if out.resolve() == data.resolve():
        raise InputError("The output folder must not be the data folder")
    if out.exists():
        if not out.is_dir():
            raise InputError("The output folder is a file")
        # The whole folder is replaced, so nothing old is left unchecked and nobody's own files are lost.
        if strangers := strangers_in(out):
            raise InputError(f"The output folder holds other files ({', '.join(strangers[:3])}). Choose a new or empty folder")


def _left_overs(out: Path) -> list[Path]:
    parent, prefix = out.resolve().parent, _work_prefix(out)
    return [path for path in parent.iterdir() if path.name.startswith(prefix)] if parent.is_dir() else []


def _work_prefix(out: Path) -> str:
    return f".{out.resolve().name}-building-"


def _restore_after_a_crash(out: Path) -> None:
    """A run that was cut off halfway through the swap left the old results in its work folder. Put them back."""
    for left_over in _left_overs(out):
        if (left_over / PREVIOUS).is_dir() and not out.exists():
            _move(left_over / PREVIOUS, out)


def _work_folder(out: Path) -> Path:
    """Beside the output folder, never in it, because it holds real identities until the run ends."""
    parent = out.resolve().parent
    parent.mkdir(parents=True, exist_ok=True)
    for left_over in _left_overs(out):
        shutil.rmtree(left_over, ignore_errors=True)  # from a run that was cut off, for example by a power failure
    return Path(tempfile.mkdtemp(prefix=_work_prefix(out), dir=parent))  # readable by the owner only


def _build(
    data: Path, work: Path, new: Path, key_path: Path, as_of: str, shift: bool
) -> tuple[Facts, IdentityFinder, list[tuple[str, str]]]:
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
        cleaner.list_own_details()
        cleaner.remove_identity_from_text(finder)
        cleaner.name_drugs()

        key = load_key(key_path)
        build_id_tables(db, key, shift)
        dataset = dataset_id(key, [*(sources[name].sha256 for name in FILES), _rules_version()])
        write_store(db, new / STORE_FILE, dataset)
        write_log(db, "rejects", new / OWNER_ONLY / "rejects.csv")
        write_log(db, "flags", new / OWNER_ONLY / "flags.csv")
        own = db.execute("""SELECT m.id, o.detail FROM own_details o
            JOIN made_up m ON m.kind = 'patient' AND m.original = o.patient""").fetchall()
        return collect_facts(db, sources, blanks, as_of, dataset), finder, own


def _rules_version() -> str:
    """Changes with any edit to this program. New rules give a new dataset, so they start a new question history."""
    files = sorted(path for path in Path(__file__).parent.iterdir() if path.suffix in (".py", ".toml"))
    return hashlib.sha256(b"".join(path.read_bytes() for path in files)).hexdigest()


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


def _publish(new: Path, out: Path, previous: Path) -> None:
    """Swap whole folders, so the results are always from one run: all old or all new."""
    try:
        if out.exists():
            _move(out, previous)
        try:
            _move(new, out)
        except OSError:
            if previous.exists():
                previous.replace(out)
            raise
    except PermissionError as error:
        raise InputError("The old results are in use. Stop the running API or program and try again") from error


def _move(source: Path, target: Path) -> None:
    for wait in (0.2, 0.4, 0.8, None):  # on Windows a virus scanner can hold a new file for a moment
        try:
            source.replace(target)
            return
        except PermissionError:
            if wait is None:
                raise
            time.sleep(wait)
