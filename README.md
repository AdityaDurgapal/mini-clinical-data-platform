# Mini Clinical Data Platform

Turns four raw patient files into one clean, private dataset, and answers questions about it with counts, never with records.

**Research question:** how many patients aged 18 or over when they first started metformin have type 2 diabetes and an HbA1c above 5.7% on a later day?
**Answer for the supplied dataset: 66 patients.**

Dumroo AI Hackathon 2026, Problem 3.

## Run it

You need Python 3.13. Nothing else has to be installed or running, and after the install step no internet or API key is needed.

```
python -m venv .venv
.venv\Scripts\activate            (macOS and Linux: source .venv/bin/activate)
python -m pip install -r requirements.txt
python -m clinical run --data "path/to/csv folder" --out results
```

The folder must contain `patients.csv`, `conditions.csv`, `medications.csv` and `observations.csv`. The supplied 1.9 million rows took 24 to 45 seconds and 0.8 GB of memory on a 16 GB laptop. Allow 1 GB of free disk space.

| In `results` | |
| --- | --- |
| `report.md` | The answer, the row accounting, and every rule with the number of rows it affected ([from the supplied data](docs/QUALITY_REPORT.md)) |
| `rejects.csv` | Every rejected or removed row: file, line, column, reason, made-up patient ID |
| `flags.csv` | Every row that was kept but changed or doubtful |
| `clinical.duckdb` | The clean store |
| `manifest.json` | What is needed to repeat the run: file fingerprints, settings, dates |
| `query_log.sqlite` | Answered questions, used to refuse ones that are too close. Keep it private |

The first run creates a secret key in `.mini-clinical` in your home folder. Made-up IDs and date shifts depend on it: keep it private, and keep it if you want the same IDs next time.

## See it handle bad data

```
python -m clinical demo
```

This runs in seconds on invented patients. It shows the answer, thirteen bad inputs with the expected and actual response, and the answer again with date shifting off. Add `--data "path/to/csv folder"` to do the same on a copy of the real data (a few minutes).

## Ask other questions

```
python -m clinical codes --out results hypertension
python -m clinical ask --out results --has "diagnosis 44054006" --without "drug metformin"
python -m clinical ask --out results --has "diagnosis 59621000" --has "drug lisinopril age > 65" --by sex
```

| Condition | Meaning |
| --- | --- |
| `diagnosis 44054006` | Has this diagnosis, on any date |
| `drug metformin` | Has started this ingredient, also as part of a combination |
| `lab 4548-4 > 5.7 %` | Has a result above this value |
| `lab 72166-2 is "Never smoker"` | Has this text result |
| `... first age >= 18` | Only the first record counts, and the patient was 18 or over that day |
| `... after drug metformin within 365 days` | On a later day than the first metformin start, at most 365 days later. Also `before` |
| `sex F`, `race white`, `age >= 65` | About the patient. Age is today's, or at death |

`--by sex`, `race`, `ethnicity`, `state` or `age` splits the count.

The same questions work over HTTP, on this computer only. Start `python -m clinical serve --out results` and open http://127.0.0.1:8000/docs, or in PowerShell:

```powershell
$body = '{"has": ["diagnosis 44054006"], "without": ["drug metformin"]}'
Invoke-RestMethod http://127.0.0.1:8000/count -Method Post -ContentType "application/json" -Body $body
```

A count under 10 is refused, and so is a question whose patients differ from an earlier answer by fewer than 10. Every refusal looks the same.

## How it works

```
4 CSV files -> reading -> cleaning -> made-up IDs, moved dates -> new database -> release gate -> results
                  |           |                                                        |
                  +-----------+--> rejects.csv, flags.csv        a name was found: nothing is published
```

| File in `clinical/` | Job |
| --- | --- |
| `config.py`, `labs.toml`, `drugs.toml` | Every rule, limit, unit and drug name. Start here to change something |
| `reading.py` | Loads the files, setting broken lines aside |
| `cleaning.py` | Applies the rules |
| `identity.py`, `privacy.py` | Finds identities in text; makes IDs and date shifts |
| `publishing.py`, `release.py` | Writes the clean store; attacks it before it is published |
| `questions.py`, `api.py` | Counts, refusals, HTTP |
| `pipeline.py`, `report.py` | Runs the steps in order; writes the report |
| `sample.py`, `demo.py` | Invented patients; the demo |

- [One-page design and limits](docs/DESIGN.md)
- [Decisions and their reasons](docs/DECISIONS.md), including how several questions together can reveal one person
- [Demo script](docs/DEMO.md)

## Tests

```
python -m pip install -r requirements-dev.txt
python -m pytest
```

All test patients are invented. The tests have been run on Windows 11; the workflow in `.github` runs them on Linux and macOS too.

## Data

The data is not in this repository. It comes from the Coherent Data Set by MITRE, which is synthetic and licensed under CC BY 4.0.
