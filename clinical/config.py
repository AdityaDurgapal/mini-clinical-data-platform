"""Every setting and rule in one place. Lab units live in labs.toml, drug names in drugs.toml."""

from __future__ import annotations

from dataclasses import dataclass

# The brief: refuse counts under 10. Change it here and every answer, breakdown and report follows.
MIN_COUNT = 10

# With --strict: different answers that may be given about one dataset. The more answers, the more can be combined, so after
# this many the data owner has to look at the history and decide whether to start a new one.
MAX_ANSWERS = 50

# Steps allowed when checking whether answers can be combined. A question that needs more is refused.
MAX_SEARCH = 20_000

# Catches typed years such as 0201. The oldest birth in the supplied data is 1911, so this leaves room.
EARLIEST_DATE = "1850-01-01"

# Ages from 90 up are stored as 90, because so few people reach them that an exact age can point to one.
TOP_AGE = 90

# Dates move by 1 to 365 days either way: enough to hide the real day and season, never zero.
MAX_SHIFT_DAYS = 365

# 20 hex characters are 80 bits. Even with a million IDs, the chance of two colliding is about 1 in 10^12.
ID_LENGTH = 20

# Longer texts are pictures or signal traces stored as text. No search can look inside a picture for a name.
MAX_TEXT = 200

# Words that mean "blank" in unit and category columns. The supplied data uses "null" as a unit.
NULL_WORDS = ("null", "n/a", "na", "none", "nan")

# Everything with one row per record goes here, readable by the data owner's account only. The rest may be shared.
OWNER_ONLY = "owner-only"

KEEP, REPLACE, SHIFT, AGE, DROP = "keep", "replace with a made-up ID", "check and shift", "turn into ages", "drop"


@dataclass(frozen=True)
class Column:
    treatment: str
    why: str = ""
    required: bool = True


# A column that is not listed here never gets past the reading step; the report names it.
COLUMNS: dict[str, dict[str, Column]] = {
    "patients": {
        "ID": Column(REPLACE),
        "BIRTHDATE": Column(AGE, "Ages are worked out from the real dates; the birth date itself is not stored"),
        "DEATHDATE": Column(SHIFT),
        "SSN": Column(REPLACE),
        "DRIVERS": Column(REPLACE),
        "PASSPORT": Column(REPLACE),
        "PREFIX": Column(REPLACE, "Part of the full name", required=False),
        "FIRST": Column(REPLACE, "Part of the full name"),
        "MIDDLE": Column(REPLACE, "Part of the full name", required=False),
        "LAST": Column(REPLACE, "Part of the full name"),
        "SUFFIX": Column(REPLACE, "Part of the full name", required=False),
        "MAIDEN": Column(REPLACE, "Joined to the first name, so common surnames cannot be counted"),
        "MARITAL": Column(DROP, "Not needed for any count, and it makes people easier to single out", required=False),
        "RACE": Column(KEEP, "Grouped counts only"),
        "ETHNICITY": Column(KEEP, "Grouped counts only"),
        "GENDER": Column(KEEP, "Grouped counts only"),
        "BIRTHPLACE": Column(DROP, "A made-up ID per town would still show the most common town", required=False),
        "ADDRESS": Column(REPLACE, "Address, city, county and ZIP become one ID"),
        "CITY": Column(REPLACE, "Part of the address"),
        "STATE": Column(KEEP, "The finest location kept"),
        "COUNTY": Column(REPLACE, "Part of the address", required=False),
        "ZIP": Column(REPLACE, "Part of the address"),
        "LAT": Column(DROP, "Points to a home", required=False),
        "LON": Column(DROP, "Points to a home", required=False),
        "HEALTHCARE_EXPENSES": Column(DROP, "An exact amount can single out one person", required=False),
        "HEALTHCARE_COVERAGE": Column(DROP, "An exact amount can single out one person", required=False),
    },
    "conditions": {
        "START": Column(SHIFT),
        "STOP": Column(SHIFT),
        "PATIENT": Column(REPLACE),
        "ENCOUNTER": Column(REPLACE),
        "CODE": Column(KEEP),
        "DESCRIPTION": Column(KEEP, "Identifying details are removed first"),
    },
    "medications": {
        "START": Column(SHIFT),
        "STOP": Column(SHIFT),
        "PATIENT": Column(REPLACE),
        "PAYER": Column(REPLACE, required=False),
        "ENCOUNTER": Column(REPLACE),
        "CODE": Column(KEEP),
        "DESCRIPTION": Column(KEEP, "Split into generic name, strength and form"),
        "BASE_COST": Column(DROP, "An exact amount can single out one person", required=False),
        "PAYER_COVERAGE": Column(DROP, "An exact amount can single out one person", required=False),
        "DISPENSES": Column(KEEP, required=False),
        "TOTALCOST": Column(DROP, "An exact amount can single out one person", required=False),
        "REASONCODE": Column(KEEP, required=False),
        "REASONDESCRIPTION": Column(KEEP, "Identifying details are removed first", required=False),
    },
    "observations": {
        "DATE": Column(SHIFT),
        "PATIENT": Column(REPLACE),
        "ENCOUNTER": Column(REPLACE),
        "CODE": Column(KEEP),
        "DESCRIPTION": Column(KEEP, "Identifying details are removed first"),
        "VALUE": Column(KEEP, "Numbers and text are stored in separate columns"),
        "UNITS": Column(KEEP),
        "TYPE": Column(KEEP, "Used to tell numbers from text"),
    },
}
FILES = tuple(COLUMNS)

# The word used in a question -> the file it looks in. Files other than medications and observations are treated as
# lists of coded events, like conditions. So a procedures.csv with those columns needs an entry in COLUMNS and one here.
EVENTS = {"diagnosis": "conditions", "drug": "medications", "lab": "observations"}
CODED_FILES = tuple(name for name in EVENTS.values() if name not in ("medications", "observations"))

REMOVE, REJECT, FLAG = "remove", "reject", "keep and flag"


@dataclass(frozen=True)
class Rule:
    action: str
    what: str
    why: str
    column: str = ""  # where the problem is, for the log; "date" means the file's own date column


RULES: dict[str, Rule] = {
    # Reading
    "WRONG_COLUMN_COUNT": Rule(
        REJECT,
        "The line has more or fewer values than the header",
        "We cannot tell which value belongs to which column",
    ),
    "BROKEN_QUOTE": Rule(
        REJECT,
        "A quote is opened and never properly closed",
        "Only that line is lost; reading restarts on the next one",
    ),
    "BAD_ENCODING": Rule(REJECT, "The line is not valid UTF-8 text", "Replacing characters would be a guess"),
    "EXACT_REPEAT": Rule(
        REMOVE,
        "Every column equals an earlier row; the first is kept",
        "Rows that differ anywhere can be separate events, so only full copies go",
    ),
    # Patients
    "MISSING_PATIENT_ID": Rule(REJECT, "The patient ID is blank", "The record cannot be linked to anyone"),
    "CONFLICTING_PATIENT": Rule(
        REJECT,
        "One patient ID has several different patient rows; all are rejected",
        "Keeping whichever came first would be a guess about who the person is",
    ),
    "UNKNOWN_PATIENT": Rule(REJECT, "The patient is not in patients.csv", "The brief requires a known patient"),
    "PATIENT_REJECTED": Rule(REJECT, "The patient's own row was rejected", "Separates a knock-on loss from an unknown ID"),
    "BIRTH_DATE_BLANKED": Rule(
        FLAG,
        "Birth date blank, impossible or in the future; age becomes unknown",
        "The person still has diagnoses to count; only age questions leave them out",
    ),
    "DEATH_DATE_BLANKED": Rule(
        FLAG,
        "Death date impossible, in the future or before birth",
        "An optional field should not remove a whole patient",
    ),
    # Dates
    "MISSING_DATE": Rule(
        REJECT,
        "Diagnosis start, drug start or lab date is blank",
        "We cannot tell when it happened, or whether it did",
        column="date",
    ),
    "IMPOSSIBLE_DATE": Rule(
        REJECT,
        "Diagnosis start, drug start or lab date is not a real date, or is before 1850",
        "30 February has no single correct reading",
        column="date",
    ),
    "FUTURE_DATE": Rule(
        REJECT, "Diagnosis start, drug start or lab date is after the as-of date", "It cannot have happened yet", column="date"
    ),
    "BEFORE_BIRTH": Rule(
        REJECT,
        "Diagnosis start, drug start or lab date is before the patient was born",
        "One of the two dates is wrong and we cannot tell which",
        column="date",
    ),
    "STOP_DATE_BLANKED": Rule(
        FLAG,
        "Stop date is impossible or before the start",
        "The start is still certain. A stop that was always blank means ongoing",
    ),
    "AFTER_DEATH": Rule(
        FLAG,
        "The event is dated after the patient's death",
        "Can be real, such as a death certificate or a late lab result",
    ),
    # Codes and values
    "MISSING_CODE": Rule(REJECT, "The code is blank", "We cannot tell what the record is about", column="CODE"),
    "MISSING_VALUE": Rule(REJECT, "The lab result is blank", "Blank is not zero", column="VALUE"),
    "NOT_A_NUMBER": Rule(
        REJECT,
        "A numeric test has a value that is not a finite number",
        "Text such as abc, NaN or infinity cannot be compared with a limit",
        column="VALUE",
    ),
    "MISSING_UNIT": Rule(REJECT, "A numeric result has no unit", "Assuming the usual unit would be a guess", column="UNITS"),
    "WRONG_UNIT": Rule(
        REJECT,
        "The unit has no known conversion to the test's unit",
        "Reading it as the test's own unit would be a guess",
        column="UNITS",
    ),
    "UNIT_NEEDS_REVIEW": Rule(
        REJECT,
        "The test is not in labs.toml, and most of its results have another unit",
        "It may well be right: set aside until a person adds the unit to labs.toml",
        column="UNITS",
    ),
    "IMPLAUSIBLE_VALUE": Rule(
        REJECT,
        "The value is outside the limits in labs.toml",
        "48% is probably 48 mmol/mol, but probably is not good enough",
        column="VALUE",
    ),
    "UNIT_CONVERTED": Rule(FLAG, "Value recalculated into the test's unit", "The formula is exact and listed in labs.toml"),
    "UNIT_RENAMED": Rule(FLAG, "Same unit under another name", "The value does not change"),
    "UNIT_LABEL_CORRECTED": Rule(
        FLAG,
        "Globulin or total protein with its g/L and g/dL label swapped",
        "The two scales are ten times apart, so the value has one possible reading",
    ),
    "NULL_WORD_BLANKED": Rule(FLAG, 'The unit is the word "null"', "It is a blank written as text"),
    "DOUBTFUL_VALUE": Rule(
        FLAG, "HbA1c of 2 to 3%", "Hardly possible in a living person, but too common here to be a typing error"
    ),
    "CONFLICTING_RESULT": Rule(
        FLAG,
        "Same patient, test and time, but different results",
        "We cannot tell which is right, and some tests really have several answers",
    ),
    # Drugs and text
    "BRAND_NAME": Rule(FLAG, "Listed only by brand; ingredients come from drugs.toml", "A person can check each line"),
    "NAMED_FROM_CODE": Rule(
        FLAG,
        "The name does not show the ingredient, but its RxNorm code or the other rows with that code do",
        "A drug code stands for exactly one product",
    ),
    "UNMAPPED_DRUG": Rule(
        FLAG,
        "No known ingredient found; the generic name stays blank",
        "Listed in the report instead of being passed off as generic",
    ),
    "LONG_TEXT_REMOVED": Rule(
        FLAG,
        f"A text of more than {MAX_TEXT} characters was cut out",
        "These are pictures and heart traces; a picture can show a name that no text search finds",
    ),
    "RARE_TEXT_REMOVED": Rule(
        FLAG,
        f"A text result that fewer than {MIN_COUNT} patients have was cut out",
        "It could be a note naming someone we have no list for, and so few patients could not be counted anyway",
    ),
    "IDENTIFIER_REMOVED": Rule(FLAG, "A name, ID, address or date was cut out of a text", "Free text is where identity hides"),
}
