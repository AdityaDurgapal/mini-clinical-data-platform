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

The folder must contain `patients.csv`, `conditions.csv`, `medications.csv` and `observations.csv`. The supplied 1.9 million rows took 24 to 66 seconds and 0.8 GB of memory on a 16 GB laptop. Allow 1 GB of free disk space. `results` must be new, empty, or from an earlier run: the whole folder is replaced at once.

| In `results` | | Who may see it |
| --- | --- | --- |
| `report.md` | The answer, the row accounting, and every rule with the number of rows it affected ([from the supplied data](docs/QUALITY_REPORT.md)) | Researchers |
| `owner-only/rejects.csv` | Every rejected or removed row: file, line, column, reason, made-up patient ID | Data owner only |
| `owner-only/flags.csv` | Every row that was kept but changed or doubtful | Data owner only |
| `owner-only/clinical.duckdb` | The clean store, with one row per record | Data owner only |
| `manifest.json` | What is needed to repeat the run: file fingerprints, settings, dates | Researchers |

Never share `owner-only`: a count-only API protects nobody if the database behind it is handed over. On macOS and Linux the folder opens only for the account that made it. On Windows it is as private as the folder you put `results` in, so choose one inside your user folder.

The first run creates a secret key in `.mini-clinical` in your home folder. Made-up IDs and date shifts depend on it: keep it private, and keep it if you want the same IDs next time. The history of answered questions is kept in the same folder, one per dataset, and running again on the same files continues it. The data owner can start a new one with `run --new-history`.

**If something does not work**

| You see | Do this |
| --- | --- |
| `activate` is blocked in PowerShell | Skip that step and type `.venv\Scripts\python` instead of `python` in every command |
| `python` is another version | Windows: `py -3.13 -m venv .venv`. macOS and Linux: `python3.13 -m venv .venv` |
| The answer is refused after you changed a rule | Add `--new-history` to `run`. The new answer is too close to the old one, and together they would expose a few patients |
| Your own questions are refused | The same check, against every earlier answer. To start with a clean slate, use `run --new-history` |
| "The output folder holds other files" | Choose a new folder for `--out` |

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
| `diagnosis 44054006` | Has this diagnosis, whenever it started |
| `drug metformin` | Has started this ingredient, also as part of a combination |
| `lab 4548-4 > 5.7 %` | Has a result above this value |
| `lab 72166-2 is "Never smoker"` | Has this text result |
| `... first age >= 18` | Only the first record counts, and the patient was 18 or over that day |
| `... after drug metformin within 365 days` | On a later day than the first metformin start, at most 365 days later. Also `before` |
| `drug metformin or drug insulin` | Meets either one. Works with any of these conditions |
| `sex F`, `race white`, `age >= 65` | About the patient. Age is today's, or at death |

`--by sex`, `race`, `ethnicity`, `state` or `age` splits the count.

The same questions work over HTTP, on this computer only. Start `python -m clinical serve --out results` and open http://127.0.0.1:8000/docs, or in PowerShell:

```powershell
$body = '{"has": ["diagnosis 44054006"], "without": ["drug metformin"]}'
Invoke-RestMethod http://127.0.0.1:8000/count -Method Post -ContentType "application/json" -Body $body
```

A count under 10 is refused. So is a question whose patients differ from an earlier answer by fewer than 10, or whose answer could be added to or subtracted from earlier ones to give the size of a group under 10. A `--without`, or either side of an `or`, that fits fewer than 10 patients is refused as well, so check its spelling with `codes`. Every refusal looks the same. After 50 different answers about one dataset, the data owner has to review the history.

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
| `questions.py`, `history.py`, `api.py` | Counts, refusals and what was answered before, HTTP |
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

To count the answer a second time, straight from the CSV files and without any of the code above:

```
python tests/independent_count.py "path/to/csv folder"
```

All test patients are invented. The workflow in `.github` runs them on Windows, Linux and macOS.

## Data

The data is not in this repository. It comes from the Coherent Data Set by MITRE, which is synthetic and licensed under CC BY 4.0. The list of metformin products in `drugs.toml` comes from RxNorm, by the U.S. National Library of Medicine.
