# Decisions

Each one has the choice, the reason, what it costs, and what would change it. Numbers are from the supplied data; the full rule table with row counts is in [QUALITY_REPORT.md](QUALITY_REPORT.md).

## How the research question is read

| Words in the brief | Our reading | Effect of the other reading |
| --- | --- | --- |
| Type 2 diabetes | SNOMED code 44054006 on any real date, before or after metformin. Prediabetes and complications have other codes | Requiring no diagnosis at all also gives 66 here |
| Aged 18 or over | Whole birthdays passed on the day of the *first* metformin start | Ignoring age also gives 66 here |
| Metformin | Any drug with that ingredient, also in a combination | Only one metformin product is in the data |
| HbA1c above 5.7% | LOINC 4548-4, strictly above | |
| After starting | A later calendar day, as the dates are written | Counting the same day gives 70 |

Dates are taken from the text without converting time zones, which could move an evening test to the next day. Someone born on 29 February has their birthday on 1 March in other years; no patient here is.

## 1. DuckDB for the clean data

**Reason.** The question scans a few whole columns once, which is what a column database is for. It is one file with no server. The first version used SQLite with Python loops: 104 seconds and a 663 MB file. This one takes 24 to 66 seconds, depending on what else the laptop is doing, and makes a 29 MB file.
**Cost.** Only one program can write at a time, so results cannot be replaced while the API is running. The question history is a small SQLite file for that reason: it must accept questions from several programs.
**Would change it.** Many people writing at once, or data larger than one disk. Then a server database.

## 2. Our own check of each line before loading

**Reason.** A line with an unclosed quote can make a CSV reader swallow the lines after it. We check each line first, so a broken one loses only itself and has a line number in the log.
**Cost.** About 9 seconds, the slowest step.

## 3. Reject, blank or repair

- **Reject** the row when the bad part is needed: an unknown patient, no code, an impossible lab date, a value that is not a number.
- **Blank the field and keep the row** when the bad part is optional. A wrong stop date does not make the start wrong. A diagnosis needs a real start date, like every other event: the brief accepts any date, but 30 February is not one. That rejects no row here.
- **Repair** only when one reading is possible: a known unit formula, or a blank drug name whose code is the same product everywhere else.

A numeric result without a unit is rejected, because assuming the usual unit is a guess. It affects no row here. Two different rows with one patient ID are both rejected with all that patient's records, because keeping the first would be a guess about who the person is.

## 4. Swapped labels of globulin and total protein

**Evidence.** Globulin has 12,773 rows labelled g/L and 10 labelled g/dL, yet all are between 2 and 4. In a living person that is g/dL. The same 12,773 panels list total protein of 60 to 85 "g/dL", which can only be g/L. After correction, albumin plus globulin is on average within 0.3 g/dL of total protein, as it should be.
**Choice.** For these two tests the size of the value decides the unit.
**Cost.** A test-specific rule. It is two entries in `labs.toml`.

## 5. Low HbA1c values are kept

4,547 results are between 2 and 3%, which is hardly possible in a living person. There are too many for typing errors, and they cannot affect a question about values above 5.7. They are kept and flagged.

Above 20% is rejected, because 48 or 60 "%" is far more likely a mmol/mol value with the wrong label. A true result above 20% would be lost, and that patient could be missing from the count. When it happens, the run prints a warning and the report lists it under "What could be missing from a count". It affects no rows here, where the highest value is 9.6%. The limit is one line in `labs.toml`.

## 6. Tests and drugs we have never seen

**A numeric test that is not in `labs.toml`** is stored in its most common unit. That does not make other units wrong, so results in them are set aside as `UNIT_NEEDS_REVIEW`, and the report lists the test until a person adds the unit.

**A drug** is recognised by the ingredient in its name, then by a table of brands. For metformin there is a third way: the 134 current RxNorm product codes that contain it, so a brand nobody has listed is still found. **Cost.** Other ingredients have no such list yet, and a withdrawn product may be missing. A drug that none of the three recognise is listed in the report, because it could be a missed patient. There are none here.

## 7. Repeats and conflicts

A repeat is a row equal to an earlier one in *every* column; 1,249 were removed. Rows that differ anywhere may be separate events. 5,838 results share patient, test and time with a different result. We cannot tell which is right, so all stay and are flagged.

## 8. Made-up IDs with a secret key

**Reason.** A plain hash of an SSN can be undone by hashing every possible SSN. With a key (HMAC-SHA256) that does not work. Each kind of ID uses the key differently, so equal passport and licence numbers do not match. Blanks stay blank.
**If the key leaks,** someone who can also guess real ID numbers could link them to made-up ones. Delete the key and run again: all IDs change.
**Not replaced but dropped:** birthplace, marital status, coordinates and exact costs. A made-up ID per birthplace would still show which town is the most common.

## 9. Date shifting

One shift per patient, from 1 to 365 days either way, for every date. The order and the days between events stay the same. Dates are checked before shifting, otherwise a shift could create a false future date. Ages are worked out before shifting: someone born on 2000-03-01 who starts on 2018-03-01 is 18, but 30 days earlier both dates would make them 17. The birth date is not stored.

## 10. Release gate

Before anything is published, `release.py` opens the finished files and checks that:

1. only approved tables and columns exist;
2. every ID has the made-up form;
3. no text contains a known name, address or ID number, a date, an email address or a phone number;
4. no text in a patient's own records contains their ordinary-looking name ("Rose") or home town;
5. no text is too long to be searched;
6. each lab test has one unit;
7. the folder holds only the five approved files, with every file that has one row per record in `owner-only`.

If one fails, nothing is published. If all pass, the whole folder is swapped with the old one, so results are never a mix of two runs. Work in progress is kept beside the output folder, never in it. If a run is cut off, the next one puts the old results back if they were being swapped, and clears the rest.

**What it cannot find:** a person who is not in `patients.csv`, such as a relative. Names after a title ("Dr. Jane Doe"), phone numbers, emails and IDs are removed for anyone, but a plain name of an unknown person ("saw Mary Smith") cannot be told from other words. So a text result is kept only if at least 10 patients have it, which a note about one person never does. **Cost.** 79 results in the supplied data, such as rare cancer stages. No question loses anything: so few patients could not be counted anyway. Names of diagnoses and drugs are not cut this way, because the data owner needs them to check the mapping, so an unknown person's name typed there would stay in the owner's database. A test switches the cleaning of texts off, as a bug might, and the gate stops the release.

It also counts patients who are the only one with their sex, race, ethnicity, state and ten-year age group: 19 of 3,539. That is reported, not blocked. Researchers never see records, and a small folder could otherwise never be published.

## 11. Questions as short sentences

`drug metformin first age >= 18` is read by one strict pattern, used by both the command line and the API. Anything else is refused as not understood. Values go to the database as parameters, and the database is opened read-only. The research question has no special code: it is three of these conditions.
**Cost.** It is a small language to learn. `or` joins two conditions, but there are no brackets.

## Several questions that together reveal one person

**The attack.** Say "patients with diabetes" gives 120 and "patients with diabetes under 90" gives 119. Both are above 10, but together they show that exactly one patient is 90 or over, and more questions of this kind reveal the rest about them. Raising a threshold in small steps, such as HbA1c above 7.1 and then 7.2, is the same attack.

**The defence that is built.**

- The API remembers the set of patients behind every answer. A new question is refused if its set differs from an earlier one by 1 to 9 people. The set of all patients counts as already answered.
- More than two answers can be combined too: all diabetics, minus the white ones, minus the black ones, leaves a small group. Patients who are in exactly the same answers form one part, and every count is a sum of parts. That is a set of equations. For every new question `history.py` solves it and searches all groups of 1 to 9 that adding and subtracting could give, also ones made of several parts. If one exists, or the search gets too long to be sure, the question is refused. The tests compare this with a separate method that tries every possible group.
- After 50 different answers about one dataset, the data owner has to look at the history before there are more.
- Running the pipeline again on the same files continues the history. Only the data owner can start a new one. The history and the results change together: if a release fails, both stay as they were.
- A "without" condition, or one side of an "or", that fits fewer than 10 patients is refused. With a typing error it would match nobody, and the count would look right but be wrong.
- The history is kept with the secret key, not with the results, because it says who is behind each answer. A condition that matches nobody is not written down, since it could hold a typed name.
- In a breakdown, small groups are hidden. If the total would give a hidden group away, the next smallest group is hidden too. The hidden groups together are also remembered, so asking for one of them later is refused.
- Every refusal has the same words and status, so 0, 9 and "too close" cannot be told apart.
- Names of rare diagnoses and drugs are not listed by the `codes` command.

**What it does not stop.**

- Outside knowledge. Someone who knows a person's age, state and diagnosis can learn more from allowed answers.
- Estimates. The check covers exact results of adding and subtracting. Someone can still work out a range, such as "between 8 and 14".
- Researchers who share answers from different copies, or answers from before and after the source files or the rules change, which starts a new history. Carrying it over would be safer, but then one added patient would turn the answer to the research question into a refusal. A data owner who releases often should compare across versions.
- A refusal is itself a small hint.
- Anyone who can open the database file. It holds one row per record, so it stays with the data owner.

**Alternatives.**

| Option | Why not here |
| --- | --- |
| Rounding | Two rounded answers can still show a difference, and the brief wants an exact count |
| Random noise with a privacy budget | The strongest protection, and the right one for a public service. It would blur the 66 |
| A fixed menu of questions | Safe, but cannot answer a new question |
| A person approves each question | Good for sensitive work, slow for exploring |

For real use I would add logins, a history per researcher and project, and human review of unusual questions.

## At 100 times the data

Checking lines in Python would take about 15 minutes, so it would be split over several processes. The clean database would be about 3 GB, which DuckDB handles. The question history would need a more compact form than lists of IDs.
