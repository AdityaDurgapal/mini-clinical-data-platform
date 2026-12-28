# Mini Clinical Data Platform on one page

**The answer is 66 patients.** A separate script that counts straight from the raw files also gives 66 (`tests/independent_count.py`). Counting was the easy part. The hard parts were knowing which rows to trust, and publishing a count without giving anyone away.

## Following one invented patient

A patient starts metformin on their 18th birthday. Their HbA1c, a blood test for long-term sugar, is stored as the text "10.2", which sorts before "5.7". So **values become numbers first**, with one unit per test.

They have another HbA1c from the day of the first tablet. The question says *after*, so **only a later day counts**. Counting the same day would give 70.

Next, their name, address and ID numbers become made-up IDs that need a secret key, and all their dates move by one secret number of days. That could push the birthday past the first tablet, so **age is worked out before dates move**. The answer is the same with moving on or off.

Last, the **release gate**, my own feature: the pipeline searches its finished output for every real name and ID number, and publishes nothing if it finds one. It earned its place when a name hidden in a lab note got past the first leak scan.

## Two decisions that mattered

**Reject, don't guess.** An HbA1c of "48 %" is probably 48 mmol/mol, but probably is not good enough. It costs us some real results. We repair only when one reading is possible: 25,546 protein results have swapped unit labels, and the two scales are too far apart to confuse.

**Remove what we cannot search.** 1,072 lab "values" are pictures of heart traces stored as text. No text search sees a name inside a picture, so any text over 200 characters is removed. So is any text result that fewer than 10 patients share, because it could be a note naming someone we have no list for. It costs us all heart traces and 79 rare results.

## Trying to break it

Thirteen bad inputs leave the answer at 66. A harder attack uses two allowed questions. Say 120 patients have diabetes and 119 of them are under 90: together, the answers expose one person. The brief asks how we would handle this, not to build it. We built it as an option, `--strict`: it remembers which patients each answer covered, treats all answers as a set of equations, and refuses a question if adding and subtracting could reveal a group of 1 to 9 people. It is off by default, because it also refuses reasonable follow-up questions.

**The weakest part:** without `--strict`, someone patient can subtract answers. Even with it, someone who already knows facts about a person can learn more. Logins and human review would be the next step.

## Limits, and what was left out

- The data is pseudonymised, not anonymous: the key and the source files together undo it. The database holds one row per record, so it sits in a folder for the data owner only. Researchers get the API.
- 5,838 results conflict with another from the same moment. They are flagged, not resolved.
- Brand names come from a hand-made table. Unknown ones are listed in the report.
- No random noise, because the brief asks for an exact answer. No logins or web pages, because the API only runs locally.
