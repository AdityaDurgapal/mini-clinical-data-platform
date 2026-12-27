# Demo script, about three minutes

Before recording: run the pipeline once, use a large font, and close other windows. No command here shows a real or synthetic patient's details.

**1. One command, and the row accounting (45 seconds).** Every row read is loaded, removed as a repeat, or rejected.

```
python -m clinical run --data "path/to/csv folder" --out results
```

**2. The research question (20 seconds).** It is three ordinary conditions, with no special code.

```
python -m clinical ask --out results --has "diagnosis 44054006" --has "drug metformin first age >= 18" --has "lab 4548-4 > 5.7 % after drug metformin"
```

It answers 66 patients.

**3. Bad inputs (75 seconds).** Point out the "48 %" that is rejected and the name that is cut out of a lab note.

```
python -m clinical demo
```

The answer is 12 before and after, because this uses the small invented dataset. Number 13 is the release gate: a name is planted in the finished database and nothing is published. The last part shows the same answer with date shifting off.

**4. The two-question attack (30 seconds).** Leave out "after drug metformin". It has 70 patients, so it looks safe, but it is refused: minus the 66, it would describe 4 people.

```
python -m clinical ask --out results --has "diagnosis 44054006" --has "drug metformin first age >= 18" --has "lab 4548-4 > 5.7 %"
```
