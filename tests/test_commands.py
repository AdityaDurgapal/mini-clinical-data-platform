"""The commands from the README, as a user runs them."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from clinical.__main__ import main
from clinical.demo import run_demo
from clinical.sample import Folder, sample_folder


def test_the_demo_passes_on_the_invented_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    said: list[str] = []
    result = run_demo(None, said.append)
    assert [case.given for case in result.results if not case.passed] == []
    assert result.passed
    assert len(result.results) == 13
    assert list(tmp_path.iterdir()) == []


def test_sample_run_ask_and_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data, out, key = tmp_path / "data", tmp_path / "out", tmp_path / "key"
    assert main(["sample", "--out", str(data)]) == 0
    assert main(["run", "--data", str(data), "--out", str(out), "--key", str(key)]) == 0
    assert "Research question: 12 patients" in capsys.readouterr().out
    assert main(["ask", "--out", str(out), "--key", str(key), "--research-question"]) == 0
    assert capsys.readouterr().out == "12 patients\n"
    assert main(["codes", "--out", str(out), "diabetes"]) == 0
    assert capsys.readouterr().out.startswith("diagnosis 44054006")


def test_a_changed_rule_needs_no_special_option(tmp_path: Path) -> None:
    """Counting the same day too gives 14 instead of 12. That is too close for a second question, but not for a new rule."""
    program = tmp_path / "program"
    shutil.copytree(Path(__file__).parent.parent / "clinical", program / "clinical")
    sample_folder().write(tmp_path / "data")

    def clinical(command: str, *more: str) -> str:
        arguments = [sys.executable, "-m", "clinical", command, "--out", "out", "--key", "key/id_key", *more]
        done = subprocess.run(arguments, cwd=program, capture_output=True, text=True, check=True)  # noqa: S603
        return done.stdout

    data = ("--data", str(tmp_path / "data"))
    assert "Research question: 12 patients" in clinical("run", *data)
    assert "Research question: 12 patients" in clinical("run", *data)
    assert clinical("ask", "--research-question") == clinical("ask", "--research-question") == "12 patients\n"

    questions = program / "clinical" / "questions.py"
    code = questions.read_text(encoding="utf-8")
    changed = code.replace('"lab 4548-4 > 5.7 % after drug metformin",\n    )', '"lab 4548-4 > 5.7 %",\n    )')
    assert changed != code
    questions.write_text(changed, encoding="utf-8")
    assert "Research question: 14 patients" in clinical("run", *data)


@pytest.mark.parametrize("name", ["nowhere", "रोगी"])
def test_mistakes_get_one_clear_line_and_no_traceback(tmp_path: Path, name: str) -> None:
    """Also for a folder name that an older Windows text encoding cannot print."""
    command = [sys.executable, "-m", "clinical", "run", "--data", str(tmp_path / name), "--out", str(tmp_path / "out")]
    done = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603 (our own command)
    assert done.returncode == 2
    assert done.stderr.startswith("Error: The data folder does not exist")
    assert len(done.stderr.splitlines()) == 1


def test_a_lookup_can_print_any_character(tmp_path: Path) -> None:
    folder = Folder()
    for number in range(1, 13):
        folder.diagnosis(folder.patient(number), code="7", text="Ménière ≥ stage 2")
    data, out = folder.write(tmp_path / "data"), tmp_path / "out"
    assert main(["run", "--data", str(data), "--out", str(out), "--key", str(tmp_path / "key")]) == 0
    command = [sys.executable, "-m", "clinical", "codes", "--out", str(out), "stage"]
    environment = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    done = subprocess.run(command, capture_output=True, check=False, env=environment)  # noqa: S603
    assert done.returncode == 0
    assert b"stage 2" in done.stdout
