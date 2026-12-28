# Data quality report

Research question: **66 patients**

Events dated after 2026-12-28 count as in the future.

## Row accounting

Every row read is loaded, removed as an exact repeat, or rejected. The run stops if these do not add up.

| File | Read | Loaded | Exact repeats removed | Rejected |
| --- | --- | --- | --- | --- |
| patients | 3,539 | 3,539 | 0 | 0 |
| conditions | 35,874 | 35,874 | 0 | 0 |
| medications | 371,210 | 371,210 | 0 | 0 |
| observations | 1,480,409 | 1,479,160 | 1,249 | 0 |
| all files | 1,891,032 | 1,889,783 | 1,249 | 0 |

In `owner-only`, `rejects.csv` lists every rejected or removed row and `flags.csv` every row that was kept but changed or doubtful, with line number, column and rule. Neither contains the original value.

## What could be missing from a count

Nothing: no lab value, unit or drug was left out as unclear.

## Rules

Rows affected in each file, including rules that found nothing.

| Rule | Action | What it does | Why | patients | conditions | medications | observations |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `WRONG_COLUMN_COUNT` | reject | The line has more or fewer values than the header | We cannot tell which value belongs to which column | 0 | 0 | 0 | 0 |
| `BROKEN_QUOTE` | reject | A quote is opened and never properly closed | Only that line is lost; reading restarts on the next one | 0 | 0 | 0 | 0 |
| `BAD_ENCODING` | reject | The line is not valid UTF-8 text | Replacing characters would be a guess | 0 | 0 | 0 | 0 |
| `EXACT_REPEAT` | remove | Every column equals an earlier row; the first is kept | Rows that differ anywhere can be separate events, so only full copies go | 0 | 0 | 0 | 1,249 |
| `MISSING_PATIENT_ID` | reject | The patient ID is blank | The record cannot be linked to anyone | 0 | 0 | 0 | 0 |
| `CONFLICTING_PATIENT` | reject | One patient ID has several different patient rows; all are rejected | Keeping whichever came first would be a guess about who the person is | 0 | 0 | 0 | 0 |
| `UNKNOWN_PATIENT` | reject | The patient is not in patients.csv | The brief requires a known patient | 0 | 0 | 0 | 0 |
| `PATIENT_REJECTED` | reject | The patient's own row was rejected | Separates a knock-on loss from an unknown ID | 0 | 0 | 0 | 0 |
| `BIRTH_DATE_BLANKED` | keep and flag | Birth date blank, impossible or in the future; age becomes unknown | The person still has diagnoses to count; only age questions leave them out | 0 | 0 | 0 | 0 |
| `DEATH_DATE_BLANKED` | keep and flag | Death date impossible, in the future or before birth | An optional field should not remove a whole patient | 0 | 0 | 0 | 0 |
| `MISSING_DATE` | reject | Diagnosis start, drug start or lab date is blank | We cannot tell when it happened, or whether it did | 0 | 0 | 0 | 0 |
| `IMPOSSIBLE_DATE` | reject | Diagnosis start, drug start or lab date is not a real date, or is before 1850 | 30 February has no single correct reading | 0 | 0 | 0 | 0 |
| `FUTURE_DATE` | reject | Diagnosis start, drug start or lab date is after the as-of date | It cannot have happened yet | 0 | 0 | 0 | 0 |
| `BEFORE_BIRTH` | reject | Diagnosis start, drug start or lab date is before the patient was born | One of the two dates is wrong and we cannot tell which | 0 | 0 | 0 | 0 |
| `STOP_DATE_BLANKED` | keep and flag | Stop date is impossible or before the start | The start is still certain. A stop that was always blank means ongoing | 0 | 0 | 70 | 0 |
| `AFTER_DEATH` | keep and flag | The event is dated after the patient's death | Can be real, such as a death certificate or a late lab result | 0 | 0 | 141 | 2,081 |
| `MISSING_CODE` | reject | The code is blank | We cannot tell what the record is about | 0 | 0 | 0 | 0 |
| `MISSING_VALUE` | reject | The lab result is blank | Blank is not zero | 0 | 0 | 0 | 0 |
| `NOT_A_NUMBER` | reject | A numeric test has a value that is not a finite number | Text such as abc, NaN or infinity cannot be compared with a limit | 0 | 0 | 0 | 0 |
| `MISSING_UNIT` | reject | A numeric result has no unit | Assuming the usual unit would be a guess | 0 | 0 | 0 | 0 |
| `WRONG_UNIT` | reject | The unit has no known conversion to the test's unit | Reading it as the test's own unit would be a guess | 0 | 0 | 0 | 0 |
| `UNIT_NEEDS_REVIEW` | reject | The test is not in labs.toml, and most of its results have another unit | It may well be right: set aside until a person adds the unit to labs.toml | 0 | 0 | 0 | 0 |
| `IMPLAUSIBLE_VALUE` | reject | The value is outside the limits in labs.toml | 48% is probably 48 mmol/mol, but probably is not good enough | 0 | 0 | 0 | 0 |
| `UNIT_CONVERTED` | keep and flag | Value recalculated into the test's unit | The formula is exact and listed in labs.toml | 0 | 0 | 0 | 0 |
| `UNIT_RENAMED` | keep and flag | Same unit under another name | The value does not change | 0 | 0 | 0 | 14,670 |
| `UNIT_LABEL_CORRECTED` | keep and flag | Globulin or total protein with its g/L and g/dL label swapped | The two scales are ten times apart, so the value has one possible reading | 0 | 0 | 0 | 25,546 |
| `NULL_WORD_BLANKED` | keep and flag | The unit is the word "null" | It is a blank written as text | 0 | 0 | 0 | 1,539 |
| `DOUBTFUL_VALUE` | keep and flag | HbA1c of 2 to 3% | Hardly possible in a living person, but too common here to be a typing error | 0 | 0 | 0 | 4,547 |
| `CONFLICTING_RESULT` | keep and flag | Same patient, test and time, but different results | We cannot tell which is right, and some tests really have several answers | 0 | 0 | 0 | 5,838 |
| `BRAND_NAME` | keep and flag | Listed only by brand; ingredients come from drugs.toml | A person can check each line | 0 | 0 | 1,431 | 0 |
| `NAMED_FROM_CODE` | keep and flag | The name does not show the ingredient, but its RxNorm code or the other rows with that code do | A drug code stands for exactly one product | 0 | 0 | 0 | 0 |
| `UNMAPPED_DRUG` | keep and flag | No known ingredient found; the generic name stays blank | Listed in the report instead of being passed off as generic | 0 | 0 | 0 | 0 |
| `LONG_TEXT_REMOVED` | keep and flag | A text of more than 200 characters was cut out | These are pictures and heart traces; a picture can show a name that no text search finds | 0 | 0 | 0 | 2,144 |
| `RARE_TEXT_REMOVED` | keep and flag | A text result that fewer than 10 patients have was cut out | It could be a note naming someone we have no list for, and so few patients could not be counted anyway | 0 | 0 | 0 | 79 |
| `IDENTIFIER_REMOVED` | keep and flag | A name, ID, address or date was cut out of a text | Free text is where identity hides | 0 | 0 | 0 | 0 |

A row can have several flags. Rows marked "keep and flag" are loaded.

## Units

| Test | Name | Written as | Really in | Stored in | Rows |
| --- | --- | --- | --- | --- | --- |
| 33914-3 | Glomerular filtration rate/1.73 sq M.predicted | mL/min | mL/min | mL/min/{1.73_m2} | 14,640 |
| 10834-0 | Globulin [Mass/volume] in Serum by calculation | g/L | g/dL | g/dL | 12,773 |
| 2885-2 | Protein [Mass/volume] in Serum or Plasma | g/dL | g/L | g/dL | 12,773 |
| 1742-6 | ALT (Elevated) | [iU]/L | [iU]/L | U/L | 10 |
| 1920-8 | AST (Elevated) | [iU]/L | [iU]/L | U/L | 10 |
| 6768-6 | Alkaline Phosphatase | [iU]/L | [iU]/L | U/L | 10 |

| Known conversion | Formula | Reason |
| --- | --- | --- |
| mmol/mol to % (4548-4 only) | 0.09148 x value +2.152 | The standard (IFCC to NGSP) HbA1c formula: 48 mmol/mol is 6.5%. |
| percent to % | 1 x value | The same unit in words. |
| [iU]/L to U/L | 1 x value | Spellings of international units per litre. |
| IU/L to U/L | 1 x value | Spellings of international units per litre. |
| mL/min to mL/min/{1.73_m2} | 1 x value | The test's own definition is already per 1.73 square metres; only the label was shortened. |
| K/uL to 10*3/uL | 1 x value | K means thousand. |
| 10*3/uL to K/uL | 1 x value | K means thousand. |
| mmHg to mm[Hg] | 1 x value | Spellings of millimetres of mercury. |
| mm Hg to mm[Hg] | 1 x value | Spellings of millimetres of mercury. |
| degC to Cel | 1 x value | Spellings of degrees Celsius. |
| °C to Cel | 1 x value | Spellings of degrees Celsius. |
| C to Cel | 1 x value | Spellings of degrees Celsius. |
| [degF] to Cel | 0.555556 x value -17.7778 | Exact by definition. |
| degF to Cel | 0.555556 x value -17.7778 | Exact by definition. |
| °F to Cel | 0.555556 x value -17.7778 | Exact by definition. |
| F to Cel | 0.555556 x value -17.7778 | Exact by definition. |
| g/L to g/dL | 0.1 x value | Ten decilitres in a litre. |
| lb to kg | 0.453592 x value | Exact by definition. |
| [lb_av] to kg | 0.453592 x value | Exact by definition. |
| g to kg | 0.001 x value | Exact by definition. |
| in to cm | 2.54 x value | Exact by definition. |
| [in_i] to cm | 2.54 x value | Exact by definition. |
| m to cm | 100 x value | Exact by definition. |
| mmol/L to mg/dL (2339-0 only) | 18.016 x value | Glucose weighs 180.16 g/mol: 5.5 mmol/L is 99 mg/dL. |
| mmol/L to mg/dL (2345-7 only) | 18.016 x value | Glucose weighs 180.16 g/mol: 5.5 mmol/L is 99 mg/dL. |
| mmol/L to mg/dL (2093-3 only) | 38.67 x value | Cholesterol weighs 386.7 g/mol: 5.2 mmol/L is 201 mg/dL. |
| mmol/L to mg/dL (2085-9 only) | 38.67 x value | Cholesterol weighs 386.7 g/mol: 5.2 mmol/L is 201 mg/dL. |
| mmol/L to mg/dL (18262-6 only) | 38.67 x value | Cholesterol weighs 386.7 g/mol: 5.2 mmol/L is 201 mg/dL. |
| mmol/L to mg/dL (2571-8 only) | 88.57 x value | The usual average for triglycerides, 885.7 g/mol: 1.7 mmol/L is 151 mg/dL. |
| umol/L to mg/dL (2160-0 only) | 0.011312 x value | Creatinine weighs 113.12 g/mol: 88.4 umol/L is 1 mg/dL. |
| umol/L to mg/dL (38483-4 only) | 0.011312 x value | Creatinine weighs 113.12 g/mol: 88.4 umol/L is 1 mg/dL. |

## Unfamiliar content

Numeric tests that are not in labs.toml, kept in their most common unit: none.

Of these, tests with results set aside because their unit differs: none.

Drugs with no known ingredient: none.

Names counted as metformin:

- 24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet (28,065 rows)

Columns we did not expect, dropped unread: none.

## Privacy

| Release check | Result |
| --- | --- |
| Only approved tables and columns | passed |
| Every ID is a made-up ID | passed |
| No name, ID number, address, contact detail, date or embedded file inside any text | passed |
| No ordinary name or home town in that patient's own records | passed |
| One unit per lab test | passed |

The same search covers this report and the logs. 19 of 3,539 patients are the only one with their combination of sex, race, ethnicity, state and ten-year age group (ages 90 and over are one group). That is why researchers get counts and never records.

The store is pseudonymised, not anonymous: whoever holds the key and the source files can link them again.

| Column | Treatment | Note |
| --- | --- | --- |
| patients.ID | replace with a made-up ID |  |
| patients.BIRTHDATE | turn into ages | Ages are worked out from the real dates; the birth date itself is not stored |
| patients.DEATHDATE | check and shift |  |
| patients.SSN | replace with a made-up ID |  |
| patients.DRIVERS | replace with a made-up ID |  |
| patients.PASSPORT | replace with a made-up ID |  |
| patients.PREFIX | replace with a made-up ID | Part of the full name |
| patients.FIRST | replace with a made-up ID | Part of the full name |
| patients.MIDDLE | replace with a made-up ID | Part of the full name |
| patients.LAST | replace with a made-up ID | Part of the full name |
| patients.SUFFIX | replace with a made-up ID | Part of the full name |
| patients.MAIDEN | replace with a made-up ID | Joined to the first name, so common surnames cannot be counted |
| patients.MARITAL | drop | Not needed for any count, and it makes people easier to single out |
| patients.RACE | keep | Grouped counts only |
| patients.ETHNICITY | keep | Grouped counts only |
| patients.GENDER | keep | Grouped counts only |
| patients.BIRTHPLACE | drop | A made-up ID per town would still show the most common town |
| patients.ADDRESS | replace with a made-up ID | Address, city, county and ZIP become one ID |
| patients.CITY | replace with a made-up ID | Part of the address |
| patients.STATE | keep | The finest location kept |
| patients.COUNTY | replace with a made-up ID | Part of the address |
| patients.ZIP | replace with a made-up ID | Part of the address |
| patients.LAT | drop | Points to a home |
| patients.LON | drop | Points to a home |
| patients.HEALTHCARE_EXPENSES | drop | An exact amount can single out one person |
| patients.HEALTHCARE_COVERAGE | drop | An exact amount can single out one person |
| conditions.START | check and shift |  |
| conditions.STOP | check and shift |  |
| conditions.PATIENT | replace with a made-up ID |  |
| conditions.ENCOUNTER | replace with a made-up ID |  |
| conditions.CODE | keep |  |
| conditions.DESCRIPTION | keep | Identifying details are removed first |
| medications.START | check and shift |  |
| medications.STOP | check and shift |  |
| medications.PATIENT | replace with a made-up ID |  |
| medications.PAYER | replace with a made-up ID |  |
| medications.ENCOUNTER | replace with a made-up ID |  |
| medications.CODE | keep |  |
| medications.DESCRIPTION | keep | Split into generic name, strength and form |
| medications.BASE_COST | drop | An exact amount can single out one person |
| medications.PAYER_COVERAGE | drop | An exact amount can single out one person |
| medications.DISPENSES | keep |  |
| medications.TOTALCOST | drop | An exact amount can single out one person |
| medications.REASONCODE | keep |  |
| medications.REASONDESCRIPTION | keep | Identifying details are removed first |
| observations.DATE | check and shift |  |
| observations.PATIENT | replace with a made-up ID |  |
| observations.ENCOUNTER | replace with a made-up ID |  |
| observations.CODE | keep |  |
| observations.DESCRIPTION | keep | Identifying details are removed first |
| observations.VALUE | keep | Numbers and text are stored in separate columns |
| observations.UNITS | keep |  |
| observations.TYPE | keep | Used to tell numbers from text |

## Blank cells in the source

| Column | Blank |
| --- | --- |
| patients.DEATHDATE | 2,000 |
| patients.DRIVERS | 55 |
| patients.PASSPORT | 104 |
| patients.PREFIX | 60 |
| patients.SUFFIX | 3,477 |
| patients.MAIDEN | 2,424 |
| patients.MARITAL | 292 |
| patients.ZIP | 1,660 |
| conditions.STOP | 22,007 |
| medications.STOP | 11,819 |
| medications.REASONCODE | 83,270 |
| medications.REASONDESCRIPTION | 83,270 |
| observations.ENCOUNTER | 69,531 |
| observations.UNITS | 51,831 |
