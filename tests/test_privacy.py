"""Nothing in any output may identify a person."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import duckdb
import pytest
from conftest import AS_OF, Builder, Built

from clinical.config import OWNER_ONLY
from clinical.identity import IdentityFinder
from clinical.pipeline import run
from clinical.privacy import build_id_tables, load_key, made_up_id, shift_days
from clinical.questions import RESEARCH_QUESTION, STORE_FILE, ask, open_store
from clinical.reading import InputError
from clinical.release import RELEASE_FILES, ReleaseRefused, check_files, check_store, require
from clinical.sample import Folder, sample_folder

KEY = b"k" * 64


def files_in(folder: Path) -> set[str]:
    return {path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()}


def test_no_personal_detail_from_the_source_is_in_any_output(sample: Built) -> None:
    """Independent of the release gate: a plain search of everything in the output folder."""
    assert files_in(sample.out) == set(RELEASE_FILES)
    texts = [sample.out / name for name in RELEASE_FILES if name != STORE_FILE]
    everything = "".join(path.read_text(encoding="utf-8") for path in texts)
    with open_store(sample.out) as db:
        tables = [name for (name,) in db.execute("SELECT table_name FROM information_schema.tables").fetchall()]
        for table in tables:
            everything += str(db.execute(f"SELECT * FROM {table}").fetchall())
    for word in (
        "Testfirst",
        "Testlast",
        "Example Lane",
        "Sampletown",
        "000-00-",
        "S0000",
        "0000-4000-8000",
        "visit-",
        "payer-1",
    ):
        assert word not in everything
    assert str(sample.data.parent) not in everything


def test_names_addresses_and_id_numbers_are_replaced_and_blanks_stay_blank(sample: Built) -> None:
    with open_store(sample.out) as db:
        total, *distinct, passports = db.execute("""
            SELECT count(*), count(DISTINCT name_id), count(DISTINCT address_id), count(DISTINCT ssn_id),
                count(DISTINCT licence_id), count(passport_id) FROM patients""").fetchall()[0]
    assert distinct == [total] * 4
    assert passports == 0


def test_made_up_ids_are_stable_and_need_the_key(sample: Built, build: Builder, tmp_path: Path) -> None:
    again, other_key = build(sample.data), build(sample.data, key_path=tmp_path / "other")
    patient = "00000000-0000-4000-8000-000000000001"
    assert again.id_of(patient) == sample.id_of(patient) != other_key.id_of(patient)
    for table in ("patients", "conditions", "medications", "observations"):
        assert again.rows(table, patient, "*") == sample.rows(table, patient, "*") != []
    assert made_up_id(KEY, "passport", "X1") != made_up_id(KEY, "licence", "X1")
    assert made_up_id(KEY, "passport", "X1")[2:] != made_up_id(KEY, "licence", "X1")[2:]


def test_the_key_is_created_outside_the_output_and_never_replaced(tmp_path: Path) -> None:
    key = load_key(tmp_path / "new" / "id_key")
    assert load_key(tmp_path / "new" / "id_key") == key
    assert len(key) == 64
    with pytest.raises(InputError, match="must not be inside the output"):
        run(tmp_path, tmp_path / "out", tmp_path / "out" / "id_key")


def test_shifts_are_never_zero_and_use_the_whole_range() -> None:
    shifts = {shift_days(KEY, str(number)) for number in range(20_000)}
    assert 0 not in shifts
    assert (min(shifts), max(shifts)) == (-365, 365)


def test_days_between_events_survive_the_shift(sample: Built) -> None:
    patient = "00000000-0000-4000-8000-000000000002"
    [(drug,)] = sample.rows("medications", patient, "date")
    [(lab,)] = sample.rows("observations", patient, "date")
    [(diagnosis,)] = sample.rows("conditions", patient, "date")
    assert (lab - drug).days == 184
    assert (drug - diagnosis).days == 416


def test_ages_of_90_and_over_are_one_group(sample: Built) -> None:
    assert sample.rows("patients", "00000000-0000-4000-8000-000000000041", "age") == [(90,)]


def test_colliding_ids_stop_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("clinical.privacy.made_up_id", lambda *_: "P-0")
    db = duckdb.connect()
    for table in ("conditions", "medications", "observations"):
        db.execute(f"CREATE TABLE {table} (encounter VARCHAR, payer VARCHAR)").fetchall()
    db.execute("CREATE TABLE rejects (patient VARCHAR)").fetchall()
    db.execute("CREATE TABLE patients AS SELECT unnest(['a', 'b']) AS id").fetchall()
    with pytest.raises(ValueError, match="collided"):
        build_id_tables(db, KEY, shift=True)


# Identity inside text


@pytest.fixture(scope="module")
def finder() -> IdentityFinder:
    finder = IdentityFinder()
    finder.add_person("p-0001-x", "999-12-3456", "S99912345", "X1234567X", "Rose522", "Hill234", None, "12 Oak Road")
    finder.add_person("p-0002-x", None, None, None, "Rose", "Day", "O'Neil", None)
    finder.add_person(
        None, None, None, None, "John", "Smith", None, "7 Elm Street", "Michael", "Sampletown", "Ohio", "Lake County", "12345"
    )
    return finder


@pytest.mark.parametrize(
    ("text", "cleaned"),
    [
        ("Seen by ROSE522 hill234 today", "Seen by [removed] today"),
        ("Hill234, Rose522", "[removed]"),
        ("Rose522_Hill234", "[removed]"),
        ("Rose522Hill234", "[removed]"),
        ("ssn 999 12 3456.", "ssn [removed]."),
        ("ssn 999123456", "ssn [removed]"),
        ("someone's 123-45-6789", "someone's [removed]"),
        ("lives at 12 oak road", "lives at [removed]"),
        ("licence S99912345", "licence [removed]"),
        ("Rose Day called", "[removed] called"),
        ("Rose O'Neil called", "[removed] called"),
        ("since 2019-01-02T10:00:00Z", "since [removed]"),
        ("John Michael Smith called", "[removed] called"),
        ("Smith, John Michael", "[removed]"),
        ("John M. Smith called", "[removed] called"),
        ("JohnMichaelSmith", "[removed]"),
        ("at 7 Elm Street, Sampletown, Ohio 12345", "at [removed]"),
        ("at 7 Elm Street, Sampletown, Lake County, 12345", "at [removed]"),
        ("near Sampletown 12345", "near [removed]"),
        ("mail jane.doe+x@example.co.uk now", "mail [removed] now"),
        ("call (617) 555-0100 or 617.555.0100", "call [removed] or [removed]"),
        ("call +91 98765 43210", "call [removed]"),
        ("born 03/15/1960", "born [removed]"),
        ("born 15 March 1960 or Mar 15, 1960", "born [removed] or [removed]"),
        ("seen by Dr. Jane A. Doe today", "seen by [removed] today"),
        ("Mrs O'Hara called", "[removed] called"),
        ("MS Contin for MS Pain, 5 ms", "MS Contin for MS Pain, 5 ms"),
        ("Michael Sampletown Ohio", "Michael Sampletown Ohio"),
        ("blood pressure 120/80, code 8302-2, 1 of 3", "blood pressure 120/80, code 8302-2, 1 of 3"),
        ("Rose hips every day", "Rose hips every day"),
        ("Never smoker", "Never smoker"),
        ("12 Oak trees", "12 Oak trees"),
    ],
)
def test_identity_is_cut_out_of_text(finder: IdentityFinder, text: str, cleaned: str) -> None:
    assert finder.redact(text) == cleaned


def test_an_ordinary_name_is_removed_from_that_persons_records_only(build: Builder) -> None:
    folder = Folder()
    rose, other = folder.patient(1, FIRST="Rose", LAST="Hill"), folder.patient(2)
    for patient in (rose, other):
        folder.diagnosis(patient, code="note", text="Rose allergy")
        folder.diagnosis(patient, text="Seen by Testfirst2 Testlast2")
    built = build(folder)
    assert ("[removed] allergy",) in built.rows("conditions", rose, "description")
    assert ("Rose allergy",) in built.rows("conditions", other, "description")
    assert ("Seen by [removed]",) in built.rows("conditions", rose, "description")
    assert "IDENTIFIER_REMOVED" in built.rules("flags", rose)


def test_a_middle_name_and_home_town_are_found_in_notes(build: Builder) -> None:
    folder = Folder()
    # The supplied files have no MIDDLE column, so this one is added by hand.
    john = folder.patient(1, FIRST="John", LAST="Smith", CITY="Reading", COUNTY="Lake County", ZIP="12345")
    other = folder.patient(2)
    folder.diagnosis(other, code="note", text="John Michael Smith resides in Reading")
    folder.diagnosis(john, code="note", text="Michael lives in Reading, Lake County")
    data = build(folder).data
    header, first, *rest = (data / "patients.csv").read_text(encoding="utf-8").splitlines()
    lines = [f"{header},MIDDLE", f"{first},Michael", *(f"{line}," for line in rest)]
    (data / "patients.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    built = build(data)
    assert built.rows("conditions", other, "description") == [("[removed] resides in Reading",)]
    assert built.rows("conditions", john, "description") == [("[removed] lives in [removed], [removed]",)]


def test_a_note_about_someone_unknown_is_removed(build: Builder) -> None:
    """Mary Smith is not in patients.csv and has no title, so nothing marks her as a person. Rare texts go by default."""
    folder = Folder()
    for number in range(1, 31):
        value = "Never smoker" if number <= 10 else "Former smoker" if number <= 19 else f"Saw Mary Smith, visit {number}"
        folder.lab(folder.patient(number), code="72166-2", value=value, unit="", kind="text")
    often = folder.patient(31)
    for day in range(10, 25):  # one patient with the same note 15 times is still one patient
        folder.lab(often, f"2016-09-{day}", "Saw Mary Smith", "", "note", "Note", "text")
    built = build(folder)
    with open_store(built.out) as db:
        stored = db.execute("SELECT value_text, count(*) FROM observations GROUP BY ALL ORDER BY ALL").fetchall()
    assert stored == [("Never smoker", 10), ("[removed]", 35)]
    assert built.rules("flags", "00000000-0000-4000-8000-000000000030") == ["RARE_TEXT_REMOVED"]


@pytest.mark.skipif(os.name == "nt", reason="Windows protects the home folder with its own access lists")
def test_other_accounts_cannot_open_the_records(sample: Built) -> None:
    assert (sample.out / OWNER_ONLY).stat().st_mode & 0o777 == 0o700


# The release gate


def test_the_gate_finds_an_ordinary_name_in_that_persons_records_only(sample: Built, tmp_path: Path) -> None:
    copy = tmp_path / "copy.duckdb"
    shutil.copyfile(sample.out / STORE_FILE, copy)
    rose, other = (sample.id_of(f"00000000-0000-4000-8000-{number:012d}") for number in (1, 2))
    with duckdb.connect(str(copy)) as db:
        db.execute("UPDATE conditions SET description = 'Rose, of New Bedford' WHERE patient_id = ?", [rose]).fetchall()
    require(check_store(copy, IdentityFinder(), [(other, "rose"), (rose, "new york")]))
    for detail in ("rose", "new bedford"):
        with pytest.raises(ReleaseRefused, match="own records: conditions.description"):
            require(check_store(copy, IdentityFinder(), [(rose, detail)]))


def test_the_gate_allows_only_approved_files(tmp_path: Path) -> None:
    (tmp_path / "report.md").write_text("fine", encoding="utf-8")
    require(check_files(tmp_path, IdentityFinder()))
    (tmp_path / "report.md").write_text("ask jane@example.com", encoding="utf-8")
    with pytest.raises(ReleaseRefused, match="report.md line 1: email"):
        require(check_files(tmp_path, IdentityFinder()))
    (tmp_path / "report.md").unlink()
    (tmp_path / "query_log.sqlite").touch()
    with pytest.raises(ReleaseRefused, match="Only approved files: query_log.sqlite"):
        require(check_files(tmp_path, IdentityFinder()))


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        ("UPDATE conditions SET description = 'call Testlast5'", "conditions.description: name"),
        ("UPDATE conditions SET description = 'since 2019-01-02'", "conditions.description: date"),
        ("UPDATE medications SET form = 'TestlastfiveS00000005'", "medications.form: driver's licence"),
        ("UPDATE patients SET ssn_id = '000-00-0005'", "patients.ssn_id"),
        ("UPDATE patients SET patient_id = NULL", "patients.patient_id"),
        ("ALTER TABLE patients ADD COLUMN email VARCHAR", "patients.email"),
        ("CREATE TABLE patients_raw (x INTEGER)", "patients_raw.x"),
        ("UPDATE observations SET value_text = repeat('A', 201)", "observations.value_text: too long"),
        ("UPDATE observations SET unit = age::VARCHAR", "One unit per lab test"),
    ],
)
def test_the_gate_refuses_a_damaged_store(sample: Built, tmp_path: Path, damage: str, message: str) -> None:
    finder = IdentityFinder()
    finder.add_person("x-0005", "000-00-0005", "S00000005", None, "Testfirst5", "Testlast5", None, None)
    copy = tmp_path / "copy.duckdb"
    shutil.copyfile(sample.out / STORE_FILE, copy)
    require(check_store(copy, finder))
    with duckdb.connect(str(copy)) as db:
        db.execute(damage).fetchall()
    with pytest.raises(ReleaseRefused, match=message) as error:
        require(check_store(copy, finder))
    assert "Testlast5" not in str(error.value)


def test_nothing_is_published_when_the_cleaning_misses_a_name(
    sample: Built, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Switch the cleaning of texts off, as a bug might, and check that the gate still catches it."""
    folder = sample_folder()
    folder.diagnosis("00000000-0000-4000-8000-000000000001", text="Reported by Testfirst2 Testlast2")
    data = folder.write(tmp_path / "data")
    monkeypatch.setattr("clinical.cleaning.Cleaner.remove_identity_from_text", lambda *_: None)
    with pytest.raises(ReleaseRefused, match="conditions.description: name"):
        run(data, tmp_path / "out", sample.key, AS_OF)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["data"]


# Publishing


def test_old_files_in_the_output_folder_stop_the_run_and_survive(sample: Built, tmp_path: Path) -> None:
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "old_patient_export.csv").write_text("mine", encoding="utf-8")
    with pytest.raises(InputError, match="holds other files .old_patient_export.csv"):
        run(sample.data, tmp_path / "out", sample.key, AS_OF)
    assert (tmp_path / "out" / "old_patient_export.csv").read_text(encoding="utf-8") == "mine"


def test_a_failed_swap_leaves_the_old_results_complete(sample: Built, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out"
    shutil.copytree(sample.out, out)
    before = {name: (out / name).read_bytes() for name in files_in(out)}
    move = Path.replace

    def fail(source: Path, target: Path) -> Path:
        if source.name == "release":
            raise PermissionError
        return move(source, target)

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(InputError, match="in use"):
        run(sample.data, out, sample.key, "2024-01-01")
    assert {name: (out / name).read_bytes() for name in files_in(out)} == before


def test_a_run_that_was_cut_off_leaves_nothing_after_the_next_one(sample: Built, tmp_path: Path) -> None:
    left_over = tmp_path / ".out-building-x"
    left_over.mkdir()
    (left_over / "raw.duckdb").touch()
    run(sample.data, tmp_path / "out", sample.key, AS_OF)
    assert [path.name for path in tmp_path.iterdir()] == ["out"]


def test_a_run_that_was_cut_off_during_the_swap_loses_no_results(sample: Built, tmp_path: Path) -> None:
    out, waiting = tmp_path / "out", tmp_path / ".out-building-x" / "previous"
    shutil.copytree(sample.out, waiting)
    with pytest.raises(InputError, match="does not exist"):
        run(tmp_path / "nowhere", out, sample.key, AS_OF)
    assert files_in(out) == set(RELEASE_FILES)


@pytest.mark.skipif(os.name == "nt", reason="Windows protects the home folder with its own access lists")
def test_the_key_and_history_become_private_even_if_they_were_not(sample: Built, tmp_path: Path) -> None:
    tmp_path.chmod(0o755)
    key = tmp_path / "id_key"
    load_key(key)
    key.chmod(0o644)
    run(sample.data, tmp_path / "out", key, AS_OF)
    [history] = tmp_path.glob("history-*")
    history.chmod(0o644)
    ask(tmp_path / "out", RESEARCH_QUESTION, tmp_path)
    assert [path.stat().st_mode & 0o777 for path in (key, history)] == [0o600, 0o600]


@pytest.mark.parametrize("step", ["check_files", "_publish"])
@pytest.mark.parametrize("new_history", [False, True])
def test_a_release_that_fails_leaves_the_history_as_it_was(
    sample: Built, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str, new_history: bool
) -> None:
    key = tmp_path / "private" / "id_key"
    run(sample.data, tmp_path / "out", key, AS_OF)
    before = {path.name: path.read_bytes() for path in key.parent.iterdir()}

    def fail(*_: object) -> None:
        raise InputError("stopped")

    monkeypatch.setattr(f"clinical.pipeline.{step}", fail)
    with pytest.raises(InputError, match="stopped"):
        run(sample.data, tmp_path / "out", key, AS_OF, new_history=new_history)
    assert {path.name: path.read_bytes() for path in key.parent.iterdir()} == before
