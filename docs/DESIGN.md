# Design walkthrough

The brief asks for a pipeline that turns four raw patient files into one clean, private dataset, and for proof that it can answer this question:

> How many patients aged 18 or over when they started metformin, with type 2 diabetes, had at least one HbA1c above 5.7% after their first metformin date?

I built it as one command that runs on any folder with the same layout. On the supplied data it answers **66 patients**. This page follows the data from the raw files to that number. The reasons behind each rule, and what each one costs, are in [DECISIONS.md](DECISIONS.md).

## 1. Reading the files

**What it does.** `reading.py` looks at every line before the database sees it. It checks that the line is valid text, that its quotes close, and that it has as many values as the header. Good lines go to DuckDB with their line number. Bad ones go to a log.

**Why I check lines myself.** A CSV reader can swallow the lines after an unclosed quote. My check loses only the broken line and starts again on the next one. It costs about 9 seconds.

**Why everything is loaded as text first.** If the database guessed the types, it could change or drop a value before a rule had judged it. Dates and numbers are converted later, each by a rule that says what happens when it fails.

**Why DuckDB.** A question scans a few whole columns of 1.9 million rows. That is what a column database is built for, and it needs no server.

## 2. Cleaning

`cleaning.py` applies the rules listed in `config.py`, in this order.

1. **Exact repeats** are removed. A repeat must match an earlier row in every column, because rows that differ anywhere can be separate events.
2. **Links and dates** are checked. A record needs a patient who is in `patients.csv`, a code, and a real date that is not in the future or before birth.
3. **Lab values** become numbers in one unit per test. The unit list and the conversion formulas are in `labs.toml`.
4. **Drug names** become ingredients, so a combination pill also counts as metformin. I use the name first, then a table of brands, then the RxNorm product code for metformin.

**What happens to a bad value.** If the row is useless without it, the row is rejected. If the field is optional, only that field is blanked. A wrong stop date does not make the start date wrong.

**When I repair.** Only if the value has one possible reading.

- An HbA1c of "30 %" is probably 30 mmol/mol, which is a healthy 4.9%. Keeping it would count the wrong patient, and converting it would be a guess, because nothing else in the row confirms the unit. So anything above 20% is rejected, with a warning.
- 12,773 globulin results are labelled g/L, but their values of 2 to 3.5 only make sense as g/dL. Trusting the label would make them ten times too small. Total protein has the opposite mistake. Here the data itself gives evidence: albumin plus globulin should roughly equal total protein. After correcting both, they differ by 0.8 g/dL on average. Before, the gap was more than 50. So for these two tests the size of the value decides the unit: globulin below 10 and total protein below 20 are read as g/dL. The 25,546 corrected rows are logged with their line numbers, so each can be traced to the source file.
- 5,838 results disagree with another from the same moment. Choosing one would be a guess, so all are kept and flagged.

**How rows are accounted for.** Each row is loaded, removed as a repeat, or rejected. If those three do not add up to the rows read, the run stops. [QUALITY_REPORT.md](QUALITY_REPORT.md) shows every rule with the number of rows it affected.

## 3. Hiding identity

**Made-up IDs.** Names, addresses and all ID numbers are replaced with IDs computed from the original and a secret key (HMAC-SHA256). The same patient always gets the same ID, so the four files still join. The key matters: without one, anyone with the original IDs could redo the hash and match them, and an SSN could be found by hashing every possible SSN. The key is created on the first run, stored outside the project and the results, and used again, so IDs stay the same from run to run.

**Moved dates.** All dates of one patient move by the same number of days, between 1 and 365, earlier or later. The time between events stays the same, so "after metformin" still means the same thing. Age is counted in whole birthdays, from the real dates, before the move. Otherwise someone who started on their 18th birthday could be counted as 17. The birth date itself is not stored.

**Text.** Known names, addresses and ID numbers are cut out of text fields. Text over 200 characters is removed, because a search cannot read it: 1,072 lab "values" are pictures of heart traces. The row stays, but its value becomes `[removed]`, so no picture reaches the database. A text result that fewer than 10 patients share is removed too, because it could be a note about someone who is not in the patient file.

**A new database.** The result is written to a new file that never held the originals. The working database, which did, is deleted when the run ends.

## 4. The release gate

This is the feature I added. Cleaning code can have bugs, so it does not approve its own work. `release.py` opens the finished files and searches them for every patient's real name, address and ID numbers. It also checks that only the expected tables, columns and files are there. If anything fails, nothing new is published and the old results stay.

The idea came from a test. A name planted inside a lab note got past an earlier scan, because that scan compared only whole cells.

The files are published as one folder, in one swap, so the results never mix two runs. Files with one row per record go into `owner-only`. The report and the run settings stay outside it and can be shared.

## 5. Answering questions

A question is a list of short conditions. The research question is three of them, with no code of its own:

```
diagnosis 44054006
drug metformin first age >= 18
lab 4548-4 > 5.7 % after drug metformin
```

Each condition finds a set of patients. The answer is the size of the overlap, so a patient with ten high results counts once.

- The diagnosis counts from any date, as the brief says.
- `first` finds the earliest metformin start, and only then tests the age. Testing age first would let an adult refill hide a start in childhood.
- `after` means a later calendar day. Counting the same day would give 70.
- `>` is strict. "5.7 or above" would give 68.

The command line and the HTTP API use the same code. They return a count, or a refusal if it is under 10. The refusal has the same words for 0 and for 9, so it gives nothing away. In a breakdown, small groups are hidden. A misspelled exclusion is refused, because it would exclude nobody and return a count that looks right.

The API cannot protect a file that lies next to it. That is why the database is in the owner-only folder: anyone who could open it would not need the API.

## How I checked it

- `tests/independent_count.py` counts from the raw files and shares no code with the pipeline. It also gives 66.
- With dates moved, which is the default, the answer is 66. With the original dates it is also 66.
- `python -m clinical demo` adds 13 bad inputs and shows the expected and the actual response to each. The supplied files break no reject rule, so these inputs are what shows that the rules work.
- The tests include random questions on invented patients, compared with a second way of counting.

## Several questions that together expose one person

70 patients minus 66 describes four people, although both counts are allowed. The brief asks how I would handle this, not to build it.

My answer is to remember which patients each count covered, treat the counts as a set of equations, and refuse a question if adding and subtracting could isolate a group of 1 to 9 people. I built this as an option, `--strict`. It is off by default, because it also refuses fair follow-up questions. So by default the API protects each answer, but not the difference between two answers. Anyone who lets others ask freely should turn it on.

## Limits, and what I left out

- **Pseudonymised, not anonymous.** The key and the source files together reverse the IDs. 19 of 3,539 patients have a unique mix of sex, race, ethnicity, state and age group.
- **Owner-only is a folder, not a login.** On macOS and Linux only the owner's account can open it. On Windows it is as private as the folder around it.
- **Unknown names.** The name of someone who is not in `patients.csv`, typed into a diagnosis or drug name, would stay in the owner's database.
- **Strict limits can lose real results.** An HbA1c above 20% is rejected. The run prints a warning when it happens. The highest value here is 9.6%.
- **Brand names** come from a table I can extend. A drug it does not know is listed in the report, because it could be a missed patient.
- **Left out:** random noise, because the brief needs an exact count, and logins, because the API runs only on the owner's computer. A shared service would need both.
