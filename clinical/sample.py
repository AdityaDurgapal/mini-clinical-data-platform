"""A small invented data folder with an answer that can be checked by hand. Nobody in it is real.

12 patients meet the research question. Every other patient misses it for one stated reason.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

DIABETES = ("44054006", "Diabetes")
METFORMIN = ("860975", "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet")
ANSWER = 12

HEADERS = {
    "patients": "Id,BIRTHDATE,DEATHDATE,SSN,DRIVERS,PASSPORT,PREFIX,FIRST,LAST,SUFFIX,MAIDEN,MARITAL,RACE,ETHNICITY,"
    "GENDER,BIRTHPLACE,ADDRESS,CITY,STATE,COUNTY,ZIP,LAT,LON,HEALTHCARE_EXPENSES,HEALTHCARE_COVERAGE",
    "conditions": "START,STOP,PATIENT,ENCOUNTER,CODE,DESCRIPTION",
    "medications": "START,STOP,PATIENT,PAYER,ENCOUNTER,CODE,DESCRIPTION,BASE_COST,PAYER_COVERAGE,DISPENSES,TOTALCOST,"
    "REASONCODE,REASONDESCRIPTION",
    "observations": "DATE,PATIENT,ENCOUNTER,CODE,DESCRIPTION,VALUE,UNITS,TYPE",
}


class Folder:
    """Rows for the four files, written with the same columns as the supplied data."""

    def __init__(self) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = {name: [] for name in HEADERS}

    def patient(self, number: int, birth: str = "1960-06-15", sex: str = "F", **more: str) -> str:
        patient_id = f"00000000-0000-4000-8000-{number:012d}"
        self.rows["patients"].append(
            {
                "Id": patient_id,
                "BIRTHDATE": birth,
                "SSN": f"000-{number // 10000:02d}-{number % 10000:04d}",
                "DRIVERS": f"S{number:08d}",
                "FIRST": f"Testfirst{number}",
                "LAST": f"Testlast{number}",
                "RACE": "white",
                "ETHNICITY": "nonhispanic",
                "GENDER": sex,
                "ADDRESS": f"{number} Example Lane",
                "CITY": "Sampletown",
                "STATE": "Massachusetts",
                "ZIP": "00000",
                **more,
            }
        )
        return patient_id

    def diagnosis(
        self, patient: str, start: str = "2015-01-10", code: str = DIABETES[0], text: str = DIABETES[1], **more: str
    ) -> None:
        self.rows["conditions"].append(
            {
                "START": start,
                "PATIENT": patient,
                "ENCOUNTER": f"visit-{patient[-4:]}",
                "CODE": code,
                "DESCRIPTION": text,
                **more,
            }
        )

    def drug(
        self, patient: str, start: str = "2016-03-01", code: str = METFORMIN[0], text: str = METFORMIN[1], **more: str
    ) -> None:
        start = start if "T" in start or len(start) != 10 else f"{start}T09:00:00Z"
        self.rows["medications"].append(
            {
                "START": start,
                "PATIENT": patient,
                "PAYER": "payer-1",
                "ENCOUNTER": f"visit-{patient[-4:]}",
                "CODE": code,
                "DESCRIPTION": text,
                **more,
            }
        )

    def lab(
        self,
        patient: str,
        date: str = "2016-09-01",
        value: str = "6.8",
        unit: str = "%",
        code: str = "4548-4",
        text: str = "Hemoglobin A1c/Hemoglobin.total in Blood",
        kind: str = "numeric",
    ) -> None:
        self.rows["observations"].append(
            {
                "DATE": date if "T" in date or len(date) != 10 else f"{date}T09:00:00Z",
                "PATIENT": patient,
                "ENCOUNTER": f"visit-{patient[-4:]}",
                "CODE": code,
                "DESCRIPTION": text,
                "VALUE": value,
                "UNITS": unit,
                "TYPE": kind,
            }
        )

    def write(self, folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        for name, header in HEADERS.items():
            with (folder / f"{name}.csv").open("w", encoding="utf-8", newline="") as file:
                writer = csv.DictWriter(file, header.split(","), restval="", lineterminator="\n")
                writer.writeheader()
                writer.writerows(self.rows[name])
        return folder

    def append_to(self, folder: Path) -> None:
        """Add the rows to existing files, following whatever column order those files have."""
        for name, rows in self.rows.items():
            path = folder / f"{name}.csv"
            with path.open(encoding="utf-8-sig", newline="") as file:
                header = [column.strip().upper() for column in next(csv.reader(file))]
            with path.open("rb+") as raw:
                raw.seek(-1, 2)
                complete = raw.read(1) == b"\n"
            with path.open("a", encoding="utf-8", newline="") as file:
                if not complete:
                    file.write("\n")
                writer = csv.writer(file, lineterminator="\n")
                for row in rows:
                    cells = {column.upper(): value for column, value in row.items()}
                    writer.writerow([cells.get(column, "") for column in header])


def sample_folder() -> Folder:
    folder = Folder()

    def person(number: int, birth: str = "1960-06-15", sex: str = "") -> str:
        return folder.patient(number, birth, sex or ("F" if number % 2 else "M"))

    # 1 to 10: plain cases. The value is text in the file, so "10.2" must not sort before "5.7".
    for number in range(1, 11):
        patient = person(number, f"19{50 + number}-06-15")
        folder.diagnosis(patient)
        folder.drug(patient)
        folder.lab(patient, value="10.2" if number == 1 else "6.8")
    # 11: turned 18 on the day metformin started. Moving both dates could make this patient 17.
    patient = person(11, "2000-03-01")
    folder.diagnosis(patient)
    folder.drug(patient, "2018-03-01")
    folder.lab(patient, "2018-09-01")
    # 12: diagnosed only after the drug and the test, which the question allows.
    patient = person(12)
    folder.diagnosis(patient, "2019-05-05")
    folder.drug(patient)
    folder.lab(patient)

    # 13: a day short of 18 at the first start, though an adult at the second one.
    patient = person(13, "2000-03-02")
    folder.diagnosis(patient)
    folder.drug(patient, "2018-03-01")
    folder.drug(patient, "2019-03-01")
    folder.lab(patient, "2019-09-01")
    # 14: the high result is from the day of the first start.
    patient = person(14)
    folder.diagnosis(patient)
    folder.drug(patient)
    folder.lab(patient, "2016-03-01T23:30:00Z")
    # 15: the high result is from before the first start.
    patient = person(15)
    folder.diagnosis(patient)
    folder.drug(patient)
    folder.lab(patient, "2015-09-01")
    # 16: exactly 5.7 is not above 5.7.
    patient = person(16)
    folder.diagnosis(patient)
    folder.drug(patient)
    folder.lab(patient, value="5.7")
    # 17: prediabetes, not type 2 diabetes.
    patient = person(17)
    folder.diagnosis(patient, code="15777000", text="Prediabetes")
    folder.drug(patient)
    folder.lab(patient)
    # 18: another drug.
    patient = person(18)
    folder.diagnosis(patient)
    folder.drug(patient, code="314076", text="lisinopril 10 MG Oral Tablet")
    folder.lab(patient)
    # 19: a high result on another test.
    patient = person(19)
    folder.diagnosis(patient)
    folder.drug(patient)
    folder.lab(patient, value="180", unit="mg/dL", code="2093-3", text="Total Cholesterol")
    # 20 to 40: healthy patients with an ordinary test, who make the total large enough for breakdowns.
    for number in range(20, 41):
        folder.lab(person(number, f"19{40 + number}-01-20"), value="5.1")
    # 41: age 90 or over, and has died.
    folder.patient(41, "1915-02-02", DEATHDATE="2012-08-08")
    return folder
