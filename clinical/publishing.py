"""Write the clean store: a new database file that never held a real identity."""

from __future__ import annotations

from pathlib import Path

import duckdb

from clinical.config import CODED_FILES, TOP_AGE

# The only tables and columns that may leave. The release gate compares the finished file with this list.
STORE = {
    "patients": [
        "patient_id",
        "name_id",
        "birth_name_id",
        "address_id",
        "ssn_id",
        "licence_id",
        "passport_id",
        "sex",
        "race",
        "ethnicity",
        "state",
        "age",
        "death_date",
    ],
    **{name: ["patient_id", "encounter_id", "code", "description", "date", "stop_date", "age"] for name in CODED_FILES},
    "medications": [
        "patient_id",
        "encounter_id",
        "payer_id",
        "code",
        "description",
        "ingredients",
        "strength",
        "form",
        "date",
        "stop_date",
        "age",
        "dispenses",
        "reason_code",
        "reason",
    ],
    "observations": [
        "patient_id",
        "encounter_id",
        "code",
        "description",
        "date",
        "age",
        "value_num",
        "value_text",
        "unit",
    ],
    "settings": ["as_of", "dataset"],
}


def _id(kind: str, original: str) -> str:
    return f"(SELECT id FROM made_up WHERE kind = '{kind}' AND original = {original})"


def _capped(age: str) -> str:
    return f"CASE WHEN {age} >= {TOP_AGE} THEN {TOP_AGE} ELSE {age} END"


_SELECT = {
    "patients": f"""
        SELECT m.id AS patient_id, {_id("name", "t.full_name")} AS name_id,
            {_id("birth_name", "t.birth_name")} AS birth_name_id, {_id("address", "t.address")} AS address_id,
            {_id("ssn", "t.ssn")} AS ssn_id, {_id("licence", "t.licence")} AS licence_id,
            {_id("passport", "t.passport")} AS passport_id, sex, race, ethnicity, state,
            {_capped("age_on(coalesce(death, as_of), birth)")} AS age, death + s.days AS death_date
        FROM patients t CROSS JOIN settings""",
    **{
        name: f"""
        SELECT m.id AS patient_id, {_id("encounter", "t.encounter")} AS encounter_id, code, description,
            start_date + s.days AS date, stop_date + s.days AS stop_date, {_capped("age")} AS age
        FROM {name} t"""
        for name in CODED_FILES
    },
    "medications": f"""
        SELECT m.id AS patient_id, {_id("encounter", "t.encounter")} AS encounter_id,
            {_id("payer", "t.payer")} AS payer_id, t.code, t.description, d.ingredients, d.strength, d.form,
            start_date + s.days AS date, stop_date + s.days AS stop_date, {_capped("age")} AS age,
            dispenses, reason_code, reason
        FROM medications t JOIN drugs d ON d.code = t.code AND d.description IS NOT DISTINCT FROM t.description""",
    "observations": f"""
        SELECT m.id AS patient_id, {_id("encounter", "t.encounter")} AS encounter_id, code, description,
            t.date + s.days AS date, {_capped("age")} AS age, value_num, value_text, unit
        FROM observations t""",
}


def write_store(db: duckdb.DuckDBPyConnection, path: Path, dataset: str) -> None:
    """Sorted by made-up ID, so the order of the rows says nothing about the order of the source files."""
    db.execute(f"ATTACH '{_escaped(path)}' AS store").fetchall()
    for table, select in _SELECT.items():
        db.execute(f"""CREATE TABLE store.{table} AS {select}
            JOIN made_up m ON m.kind = 'patient' AND m.original = t.patient
            JOIN shifts s ON s.id = t.patient ORDER BY ALL""").fetchall()
    db.execute("CREATE TABLE store.settings AS SELECT as_of, ? AS dataset FROM settings", [dataset]).fetchall()
    db.execute("DETACH store").fetchall()


def write_log(db: duckdb.DuckDBPyConnection, table: str, path: Path) -> None:
    """The rejects or flags log: where the problem is and what it was, never the value itself."""
    db.execute(f"""COPY (
        SELECT file, line, column_name AS "column", rule, m.id AS patient_id
        FROM {table} t LEFT JOIN made_up m ON m.kind = 'patient' AND m.original = t.patient
        ORDER BY file, line, rule) TO '{_escaped(path)}' (HEADER)""").fetchall()


def _escaped(path: Path) -> str:
    return str(path).replace("'", "''")
