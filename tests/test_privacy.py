"""Nothing in any output may identify a person."""

from __future__ import annotations

import shutil
from pathlib import Path

import duckdb
import pytest
from conftest import AS_OF, Builder, Built

from clinical.identity import IdentityFinder
from clinical.pipeline import run
from clinical.privacy import build_id_tables, load_key, made_up_id, shift_days
from clinical.questions import STORE_FILE, open_store
from clinical.reading import InputError
from clinical.release import ReleaseRefused, check_store, require
from clinical.sample import Folder, sample_folder

KEY = b"k" * 64


def test_no_personal_detail_from_the_source_is_in_any_output(sample: Built) -> None:
    """Independent of the release gate: a plain search of everything in the output folder."""
    everything = "".join(p.read_text(encoding="utf-8") for p in sample.out.iterdir() if p.suffix in (".md", ".csv", ".json"))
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
        folder.lab(patient, code="note", value="Rose allergy", unit="", kind="text")
        folder.diagnosis(patient, text="Seen by Testfirst2 Testlast2")
    built = build(folder)
    assert built.rows("observations", rose, "value_text") == [("[removed] allergy",)]
    assert built.rows("observations", other, "value_text") == [("Rose allergy",)]
    assert built.rows("conditions", rose, "description") == [("Seen by [removed]",)]
    assert "IDENTIFIER_REMOVED" in built.rules("flags", rose)


# The release gate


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
    copy = tmp_path / STORE_FILE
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
    assert list((tmp_path / "out").iterdir()) == []
