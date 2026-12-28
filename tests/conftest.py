"""Shared folders. Most tests look at one messy folder that is built once, so the whole suite takes seconds."""

from __future__ import annotations

import csv
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from clinical.config import OWNER_ONLY
from clinical.pipeline import RunResult, run
from clinical.privacy import load_key, made_up_id
from clinical.questions import open_store
from clinical.sample import Folder, sample_folder

AS_OF = "2024-06-30"


@dataclass
class Built:
    data: Path
    out: Path
    key: Path
    result: RunResult

    def id_of(self, patient: str) -> str:
        return made_up_id(load_key(self.key), "patient", patient)

    def rows(self, table: str, patient: str, columns: str) -> list[tuple[Any, ...]]:
        with open_store(self.out) as db:
            query = f"SELECT {columns} FROM {table} WHERE patient_id = ? ORDER BY ALL"
            return db.execute(query, [self.id_of(patient)]).fetchall()

    def rules(self, log: str, patient: str) -> list[str]:
        with (self.out / OWNER_ONLY / f"{log}.csv").open(encoding="utf-8", newline="") as file:
            return sorted(row["rule"] for row in csv.DictReader(file) if row["patient_id"] == self.id_of(patient))


Builder = Callable[..., Built]


@pytest.fixture(autouse=True)
def private(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every test starts with an empty question history and never touches the one in the home folder."""
    folder = tmp_path_factory.mktemp("private")
    monkeypatch.setattr("clinical.questions.DEFAULT_KEY", folder / "id_key")
    return folder


@pytest.fixture(scope="session")
def build(tmp_path_factory: pytest.TempPathFactory) -> Builder:
    key = tmp_path_factory.mktemp("key") / "id_key"

    def build_folder(folder: Folder | Path, **options: Any) -> Built:
        place = tmp_path_factory.mktemp("folder with a space")
        data = folder.write(place / "data") if isinstance(folder, Folder) else folder
        options = {"key_path": key, "as_of": AS_OF, **options}
        result = run(data, place / "out", **options)
        return Built(data, place / "out", options["key_path"], result)

    return build_folder


@pytest.fixture(scope="session")
def sample(build: Builder) -> Built:
    return build(sample_folder())
