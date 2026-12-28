"""Apply the rules in config.RULES to the raw tables, one SQL statement per file.

Input:  <file>_raw, all text, with line numbers.
Output: <file> with typed columns, plus the rejects and flags tables.
Everything here still holds real identities and dates. It lives in a temporary
database that is deleted at the end of the run.
"""

from __future__ import annotations

from typing import Any

import duckdb

from clinical.config import CODED_FILES, COLUMNS, EARLIEST_DATE, FILES, MAX_TEXT, MIN_COUNT, NULL_WORDS, RULES
from clinical.identity import REDACTED, IdentityFinder, own_details
from clinical.reading import SourceFile
from clinical.reference import lab_rules, lab_units, product_ingredients, read_drug_name

_TIMESTAMP = r"\d{4}-\d{2}-\d{2}([T ]([01]\d|2[0-3]):[0-5]\d(:[0-5]\d(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?"
_NUMBER = r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?"

# The date is taken from the text as written. Converting time zones could move an evening record to the next day.
_MACROS = f"""
CREATE MACRO text_of(x) AS nullif(trim(x, ' ' || chr(9)), '');
CREATE MACRO word_of(x) AS CASE WHEN lower(text_of(x)) NOT IN {NULL_WORDS} THEN text_of(x) END;
CREATE MACRO day_of(x) AS CASE WHEN regexp_full_match(text_of(x), '{_TIMESTAMP}')
    THEN try_cast(left(text_of(x), 10) AS DATE) END;
CREATE MACRO number_of(x) AS CASE WHEN regexp_full_match(text_of(x), '{_NUMBER}')
    AND isfinite(try_cast(text_of(x) AS DOUBLE)) THEN try_cast(text_of(x) AS DOUBLE) END;
CREATE MACRO date_rule(x, birth, as_of) AS CASE
    WHEN text_of(x) IS NULL THEN 'MISSING_DATE'
    WHEN day_of(x) IS NULL OR day_of(x) < DATE '{EARLIEST_DATE}' THEN 'IMPOSSIBLE_DATE'
    WHEN day_of(x) > as_of THEN 'FUTURE_DATE'
    WHEN day_of(x) < birth THEN 'BEFORE_BIRTH' END;
-- Whole birthdays passed. Someone born on 29 February has their birthday on 1 March in other years.
CREATE MACRO age_on(day, birth) AS year(day) - year(birth)
    - CASE WHEN (month(day), day(day)) < (month(birth), day(birth)) THEN 1 ELSE 0 END;
"""

# Shared first checks for the three files that point at a patient.
_LINK_RULES = """
    WHEN text_of(r.PATIENT) IS NULL THEN 'MISSING_PATIENT_ID'
    WHEN text_of(r.PATIENT) IN (SELECT id FROM rejected_patients) THEN 'PATIENT_REJECTED'
    WHEN p.id IS NULL THEN 'UNKNOWN_PATIENT'
    WHEN text_of(r.CODE) IS NULL THEN 'MISSING_CODE'"""


class Cleaner:
    def __init__(self, db: duckdb.DuckDBPyConnection, sources: dict[str, SourceFile], as_of: str) -> None:
        self.db = db
        self.sources = sources
        self.sql(_MACROS)
        self.sql("CREATE TABLE settings AS SELECT ?::DATE AS as_of", [as_of])
        self.sql("CREATE TABLE rejects (file VARCHAR, line BIGINT, column_name VARCHAR, rule VARCHAR, patient VARCHAR)")
        self.sql("CREATE TABLE flags AS FROM rejects")

    def sql(self, query: str, values: list[Any] | None = None) -> list[tuple[Any, ...]]:
        return self.db.execute(query, values).fetchall() if values else self.db.execute(query).fetchall()

    def run(self) -> None:
        for name in FILES:
            bad = self.sources[name].bad_lines
            self.sql(
                "INSERT INTO rejects SELECT ?, unnest(?::BIGINT[]), NULL, unnest(?::VARCHAR[]), NULL",
                [name, [line for line, _ in bad], [rule for _, rule in bad]],
            )
            self._remove_exact_repeats(name)
        self._clean_patients()
        for name in CODED_FILES:
            self._clean_coded_events(name)
        self._clean_medications()
        self._clean_observations()
        for name in FILES:
            self.sql(f"DROP TABLE {name}_raw")

    # Steps shared by all files

    def _remove_exact_repeats(self, name: str) -> None:
        """Compare every source column, including ones we will not keep, while the text is still untouched."""
        columns = ", ".join('"' + c.replace('"', '""') + '"' for c in self.sources[name].header)
        patient = "ID" if name == "patients" else "PATIENT"
        self.sql(f"""
            INSERT INTO rejects SELECT '{name}', line, NULL, 'EXACT_REPEAT', text_of({patient}) FROM {name}_raw
            QUALIFY row_number() OVER (PARTITION BY {columns} ORDER BY line) > 1""")
        self.sql(f"""DELETE FROM {name}_raw WHERE line IN
            (SELECT line FROM rejects WHERE file = '{name}' AND rule = 'EXACT_REPEAT')""")

    def _move_rejects(self, name: str, date_column: str = "") -> None:
        """Move rows with a broken rule from the table to the rejects log."""
        cases = " ".join(
            f"WHEN '{name}' THEN '{date_column if rule.column == 'date' else rule.column}'"
            for name, rule in RULES.items()
            if rule.column
        )
        patient_column = "ID" if name == "patients" else "PATIENT"
        self.sql(f"""INSERT INTO rejects SELECT '{name}', line, CASE rule {cases} ELSE '{patient_column}' END,
            rule, patient FROM {name} WHERE rule IS NOT NULL""")
        self.sql(f"DELETE FROM {name} WHERE rule IS NOT NULL")
        self.sql(f"ALTER TABLE {name} DROP COLUMN rule")

    def _flag(self, name: str, column: str, rule: str, where: str) -> None:
        self.sql(f"INSERT INTO flags SELECT '{name}', line, '{column}', '{rule}', patient FROM {name} WHERE {where}")

    # One step per file

    def _clean_patients(self) -> None:
        self.sql("""
            CREATE TABLE patients AS SELECT
                line, text_of(ID) AS id, text_of(ID) AS patient,
                day_of(BIRTHDATE) AS birth, day_of(DEATHDATE) AS death,
                coalesce(date_rule(BIRTHDATE, NULL, as_of), '') <> '' AS bad_birth,
                text_of(DEATHDATE) IS NOT NULL
                    AND date_rule(DEATHDATE, CASE WHEN date_rule(BIRTHDATE, NULL, as_of) IS NULL
                        THEN day_of(BIRTHDATE) END, as_of) IS NOT NULL AS bad_death,
                word_of(GENDER) AS sex, word_of(RACE) AS race, word_of(ETHNICITY) AS ethnicity, word_of(STATE) AS state,
                text_of(SSN) AS ssn, text_of(DRIVERS) AS licence, text_of(PASSPORT) AS passport,
                text_of(FIRST) AS first_name, text_of(LAST) AS last_name, text_of(MAIDEN) AS maiden_name,
                text_of(MIDDLE) AS middle_name, text_of(CITY) AS city, text_of(COUNTY) AS county, text_of(ZIP) AS zip_code,
                nullif(concat_ws(' ', text_of(PREFIX), text_of(FIRST), text_of(MIDDLE), text_of(LAST), text_of(SUFFIX)), '')
                    AS full_name,
                text_of(FIRST) || ' ' || text_of(MAIDEN) AS birth_name,
                text_of(ADDRESS) AS street,
                nullif(concat_ws(', ', text_of(ADDRESS), text_of(CITY), text_of(COUNTY), text_of(ZIP)), '') AS address,
                CASE WHEN text_of(ID) IS NULL THEN 'MISSING_PATIENT_ID'
                     WHEN count(*) OVER (PARTITION BY text_of(ID)) > 1 THEN 'CONFLICTING_PATIENT' END AS rule
            FROM patients_raw, settings""")
        self.sql("CREATE TABLE rejected_patients AS SELECT DISTINCT id FROM patients WHERE rule = 'CONFLICTING_PATIENT'")
        # Rejected rows are still people: their details must never appear in an output either.
        self.sql("""CREATE TABLE known_people AS
            SELECT DISTINCT id, ssn, licence, passport, first_name, last_name, maiden_name, street,
                middle_name, city, state, county, zip_code FROM patients""")
        self._move_rejects("patients")
        self._flag("patients", "BIRTHDATE", "BIRTH_DATE_BLANKED", "bad_birth")
        self._flag("patients", "DEATHDATE", "DEATH_DATE_BLANKED", "bad_death")
        self.sql(
            "UPDATE patients SET birth = CASE WHEN NOT bad_birth THEN birth END, death = CASE WHEN NOT bad_death THEN death END"
        )

    def _clean_coded_events(self, name: str) -> None:
        self.sql(f"""
            CREATE TABLE {name} AS SELECT
                r.line, text_of(r.PATIENT) AS patient, text_of(r.ENCOUNTER) AS encounter, text_of(r.CODE) AS code,
                text_of(r.DESCRIPTION) AS description,
                day_of(r.START) AS start_date, day_of(r.STOP) AS stop_date, text_of(r.STOP) IS NOT NULL AS has_stop,
                p.birth, p.death, CASE {_LINK_RULES} ELSE date_rule(r.START, p.birth, as_of) END AS rule
            FROM {name}_raw r CROSS JOIN settings LEFT JOIN patients p ON p.id = text_of(r.PATIENT)""")
        self._move_rejects(name, "START")
        self._finish_events(name, "start_date", "START")

    def _clean_medications(self) -> None:
        self.sql(f"""
            CREATE TABLE medications AS SELECT
                r.line, text_of(r.PATIENT) AS patient, text_of(r.ENCOUNTER) AS encounter, text_of(r.PAYER) AS payer,
                text_of(r.CODE) AS code, text_of(r.DESCRIPTION) AS description,
                day_of(r.START) AS start_date, day_of(r.STOP) AS stop_date, text_of(r.STOP) IS NOT NULL AS has_stop,
                try_cast(number_of(r.DISPENSES) AS INTEGER) AS dispenses,
                word_of(r.REASONCODE) AS reason_code, word_of(r.REASONDESCRIPTION) AS reason,
                p.birth, p.death,
                CASE {_LINK_RULES} ELSE date_rule(r.START, p.birth, as_of) END AS rule
            FROM medications_raw r CROSS JOIN settings LEFT JOIN patients p ON p.id = text_of(r.PATIENT)""")
        self._move_rejects("medications", "START")
        self._finish_events("medications", "start_date", "START")

    def _finish_events(self, name: str, date: str, column: str) -> None:
        """Check stop dates, note events after death, and work out ages from the real dates."""
        if name != "observations":
            self._flag(
                name,
                "STOP",
                "STOP_DATE_BLANKED",
                f"has_stop AND (stop_date IS NULL OR stop_date < DATE '{EARLIEST_DATE}' OR stop_date < start_date)",
            )
            self.sql(f"""UPDATE {name} SET stop_date = NULL
                WHERE stop_date < DATE '{EARLIEST_DATE}' OR stop_date < start_date""")
        self._flag(name, column, "AFTER_DEATH", f"{date} > death")
        self.sql(f"ALTER TABLE {name} ADD COLUMN age INTEGER")
        self.sql(f"UPDATE {name} SET age = age_on({date}, birth) WHERE birth IS NOT NULL AND {date} IS NOT NULL")

    def _clean_observations(self) -> None:
        self._load_lab_rules()
        self.sql(f"""
            CREATE TABLE observations AS
            WITH linked AS (
                SELECT r.*, p.birth, p.death, as_of, lab.unit AS standard, lab.litre_from, lab.low, lab.high,
                    number_of(r.VALUE) AS num, word_of(r.UNITS) AS written,
                    -- A listed test must be a number, whatever TYPE says.
                    lab.code IS NOT NULL OR coalesce(lower(text_of(r.TYPE)), CASE WHEN num IS NOT NULL THEN 'numeric' END)
                        = 'numeric' AS is_number,
                    CASE {_LINK_RULES} ELSE date_rule(r.DATE, p.birth, as_of) END AS first_rule
                FROM observations_raw r CROSS JOIN settings
                LEFT JOIN patients p ON p.id = text_of(r.PATIENT)
                LEFT JOIN labs lab ON lab.code = text_of(r.CODE)
            ), labelled AS (
                SELECT *, CASE WHEN litre_from IS NOT NULL AND lower(written) IN ('g/l', 'g/dl')
                    THEN CASE WHEN num >= litre_from THEN 'g/L' ELSE 'g/dL' END ELSE written END AS actual
                FROM linked
            ), converted AS (
                SELECT l.*, c.slope,
                    CASE WHEN standard IS NULL OR lower(actual) = lower(standard) THEN num
                         ELSE round(num * c.slope + c.intercept, 4) END AS result,
                    CASE WHEN standard IS NULL THEN written
                         WHEN lower(actual) = lower(standard) OR c.slope IS NOT NULL THEN standard END AS unit
                FROM labelled l LEFT JOIN conversions c
                    ON lower(c.from_unit) = lower(l.actual) AND c.to_unit = l.standard AND c.test IN ('any', text_of(l.CODE))
            )
            SELECT line, text_of(PATIENT) AS patient, text_of(ENCOUNTER) AS encounter, text_of(CODE) AS code,
                text_of(DESCRIPTION) AS description, day_of(DATE) AS date, text_of(DATE) AS moment, birth, death,
                standard, CASE WHEN is_number THEN result END AS value_num,
                CASE WHEN NOT is_number THEN text_of(VALUE) END AS value_text,
                CASE WHEN is_number THEN unit ELSE written END AS unit, written, actual, slope, text_of(UNITS) AS raw_unit,
                CASE WHEN first_rule IS NOT NULL THEN first_rule
                     WHEN text_of(VALUE) IS NULL THEN 'MISSING_VALUE'
                     WHEN is_number AND num IS NULL THEN 'NOT_A_NUMBER'
                     WHEN is_number AND written IS NULL THEN 'MISSING_UNIT'
                     WHEN is_number AND unit IS NULL THEN 'WRONG_UNIT'
                     WHEN is_number AND (result < low OR result > high) THEN 'IMPLAUSIBLE_VALUE' END AS rule
            FROM converted""")
        # A test we have no unit for: its most common unit is stored, ties go to the first by name. Results in another
        # unit may be right, so they are set aside for a person to map, under a rule of their own.
        self.sql("""
            UPDATE observations SET rule = 'UNIT_NEEDS_REVIEW' WHERE rule IS NULL AND standard IS NULL AND value_num IS NOT NULL
            AND (code, unit) NOT IN (
                SELECT (code, unit) FROM observations WHERE rule IS NULL AND standard IS NULL AND value_num IS NOT NULL
                GROUP BY code, unit QUALIFY row_number() OVER (PARTITION BY code ORDER BY count(*) DESC, unit) = 1)""")
        self.sql("""CREATE TABLE unit_reviews AS SELECT code, count(*) AS n FROM observations
            WHERE rule = 'UNIT_NEEDS_REVIEW' GROUP BY code""")
        self._move_rejects("observations", "DATE")

        self._flag("observations", "UNITS", "UNIT_LABEL_CORRECTED", "value_num IS NOT NULL AND written <> actual")
        self._flag(
            "observations",
            "UNITS",
            "UNIT_CONVERTED",
            "value_num IS NOT NULL AND written = actual AND lower(actual) <> lower(standard) AND slope <> 1",
        )
        self._flag(
            "observations",
            "UNITS",
            "UNIT_RENAMED",
            "value_num IS NOT NULL AND written = actual AND actual <> standard AND coalesce(slope, 1) = 1",
        )
        self._flag("observations", "UNITS", "NULL_WORD_BLANKED", "raw_unit IS NOT NULL AND written IS NULL")
        self._flag(
            "observations",
            "VALUE",
            "DOUBTFUL_VALUE",
            "EXISTS (SELECT 1 FROM labs WHERE labs.code = observations.code AND value_num < labs.flag_below)",
        )
        self.sql("""
            INSERT INTO flags SELECT 'observations', line, 'VALUE', 'CONFLICTING_RESULT', patient FROM observations
            QUALIFY count(DISTINCT coalesce(value_text, value_num::VARCHAR))
                OVER (PARTITION BY patient, code, description, moment) > 1""")
        self.sql("""CREATE TABLE unit_changes AS SELECT code, any_value(description) AS test, written, actual, unit, count(*) AS n
            FROM observations WHERE value_num IS NOT NULL AND (written <> actual OR actual <> unit) GROUP BY ALL""")
        self._finish_events("observations", "date", "DATE")

    def _load_lab_rules(self) -> None:
        rules = lab_rules()
        swapped = {r["test"]: r["litre_from"] for r in rules["swapped_labels"]}
        limits = {r["test"]: r for r in rules["limits"]}
        self._create(
            "labs",
            "code VARCHAR, unit VARCHAR, litre_from DOUBLE, low DOUBLE, high DOUBLE, flag_below DOUBLE",
            [
                (code, unit, swapped.get(code), *(limits.get(code, {}).get(key) for key in ("low", "high", "flag_below")))
                for code, unit in lab_units().items()
            ],
        )
        self._create(
            "conversions",
            "test VARCHAR, from_unit VARCHAR, to_unit VARCHAR, slope DOUBLE, intercept DOUBLE",
            [(c["test"], c["from"], c["to"], c["slope"], c["intercept"]) for c in rules["conversions"]],
        )

    def _create(self, name: str, columns: str, rows: list[tuple[Any, ...]]) -> None:
        """Create a small table from Python values in one step; row by row would be slow."""
        self.sql(f"CREATE TABLE {name} ({columns})")
        types = [column.split()[1] for column in columns.split(", ")]
        lists = [[row[i] for row in rows] for i in range(len(types))]
        self.sql(f"INSERT INTO {name} SELECT {', '.join(f'unnest(?::{kind}[])' for kind in types)}", lists)

    # Text that needs Python: once per distinct value, not once per row

    TEXT_COLUMNS = (
        *((name, "description") for name in CODED_FILES),
        ("medications", "description"),
        ("medications", "reason"),
        ("observations", "description"),
        ("observations", "value_text"),
        ("observations", "unit"),
    )

    def list_own_details(self) -> None:
        """Details that are ordinary words, listed per patient. The release gate uses the same list."""
        people = self.sql("SELECT id, first_name, middle_name, last_name, maiden_name, city, county, zip_code FROM patients")
        details = [(person[0], detail) for person in people for detail in sorted(own_details(person[1:5], person[5:]))]
        self._create("own_details", "patient VARCHAR, detail VARCHAR", details)

    def remove_identity_from_text(self, finder: IdentityFinder) -> None:
        for table, column in self.TEXT_COLUMNS:
            self._flag(table, column, "LONG_TEXT_REMOVED", f"length({column}) > {MAX_TEXT}")
            self.sql(f"UPDATE {table} SET {column} = '{REDACTED}' WHERE length({column}) > {MAX_TEXT}")
            changed = [
                (old, new)
                for (old,) in self.sql(f"SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL")
                if (new := finder.redact(old)) != old
            ]
            self._replace_text(table, column, [(None, old, new) for old, new in changed])
            # An ordinary-looking name or town ("Rose", "Reading") is only cut out of that person's own records.
            own = self.sql(f"""
                SELECT t.patient, t.{column}, list(DISTINCT o.detail)
                FROM {table} t JOIN own_details o ON o.patient = t.patient
                WHERE contains(lower(t.{column}), split_part(o.detail, ' ', 1)) GROUP BY ALL""")
            self._replace_text(
                table,
                column,
                [(patient, old, new) for patient, old, details in own if (new := finder.redact(old, details)) != old],
            )

        # What is left could still name someone we have no list for. A text that enough patients share cannot be such a note.
        rare = f"""value_text <> '{REDACTED}' AND lower(value_text) IN (SELECT lower(value_text) FROM observations
            GROUP BY lower(value_text) HAVING count(DISTINCT patient) < {MIN_COUNT})"""
        self._flag("observations", "VALUE", "RARE_TEXT_REMOVED", rare)
        self.sql(f"UPDATE observations SET value_text = '{REDACTED}' WHERE {rare}")

    def _replace_text(self, table: str, column: str, changes: list[tuple[str | None, str, str]]) -> None:
        for patient, old, new in changes:
            where = f"{column} = ? AND (? IS NULL OR patient = ?)"
            self.sql(
                f"""INSERT INTO flags SELECT '{table}', line, '{column}', 'IDENTIFIER_REMOVED', patient
                FROM {table} WHERE {where}""",
                [old, patient, patient],
            )
            self.sql(f"UPDATE {table} SET {column} = ? WHERE {where}", [new, old, patient, patient])

    def name_drugs(self) -> None:
        rows = []
        for code, description in self.sql("SELECT DISTINCT code, description FROM medications"):
            drug = read_drug_name(description or "")
            rule = "BRAND_NAME" if drug.from_brand else None if drug.complete else "UNMAPPED_DRUG"
            ingredients = set(drug.ingredients)
            if missing := product_ingredients().get(code, set()) - ingredients:
                ingredients |= missing
                rule = "NAMED_FROM_CODE"
            rows.append((code, description, sorted(ingredients), drug.strength, drug.form, rule))
        self._create(
            "drugs",
            "code VARCHAR, description VARCHAR, ingredients VARCHAR[], strength VARCHAR, form VARCHAR, rule VARCHAR",
            rows,
        )
        # One code is one product, so a blank or garbled name can borrow the name its code always has elsewhere.
        self.sql("""
            UPDATE drugs SET ingredients = known.ingredients, rule = 'NAMED_FROM_CODE'
            FROM (SELECT code, any_value(ingredients) AS ingredients FROM drugs WHERE len(ingredients) > 0
                  GROUP BY code HAVING count(DISTINCT ingredients) = 1) AS known
            WHERE known.code = drugs.code AND len(drugs.ingredients) = 0""")
        self.sql("""INSERT INTO flags SELECT 'medications', m.line, 'DESCRIPTION', d.rule, m.patient FROM medications m
            JOIN drugs d ON d.code = m.code AND d.description IS NOT DISTINCT FROM m.description WHERE d.rule IS NOT NULL""")


def blank_counts(db: duckdb.DuckDBPyConnection, sources: dict[str, SourceFile]) -> list[tuple[str, str, int]]:
    """Count blanks per listed column before anything is changed."""
    result = []
    for name in FILES:
        columns = [c for c in COLUMNS[name] if c in sources[name].header]
        counts = db.execute(
            "SELECT " + ", ".join(f"count(*) FILTER (trim({c}) = '' OR {c} IS NULL)" for c in columns) + f" FROM {name}_raw"
        ).fetchall()[0]
        result += [(name, column, count) for column, count in zip(columns, counts, strict=True) if count]
    return result
