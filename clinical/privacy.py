"""Made-up IDs and date shifts, both derived from one secret key."""

from __future__ import annotations

import hmac
import os
import secrets
from contextlib import suppress
from functools import partial
from pathlib import Path

import duckdb

from clinical.config import EVENTS, ID_LENGTH, MAX_SHIFT_DAYS

# Outside the project and the output folder, so neither can be shared with the key inside.
DEFAULT_KEY = Path.home() / ".mini-clinical" / "id_key"

# Kind of ID -> (prefix, where the originals are). Each kind has its own namespace, so an equal
# passport and licence number do not get the same made-up ID.
_KINDS = {
    "patient": ("P", "SELECT id FROM patients UNION SELECT patient FROM rejects"),
    "encounter": ("E", " UNION ".join(f"SELECT encounter FROM {name}" for name in EVENTS.values())),
    "payer": ("Y", "SELECT payer FROM medications"),
    "name": ("N", "SELECT full_name FROM patients"),
    "birth_name": ("M", "SELECT birth_name FROM patients"),
    "address": ("A", "SELECT address FROM patients"),
    "ssn": ("S", "SELECT ssn FROM patients"),
    "licence": ("L", "SELECT licence FROM patients"),
    "passport": ("T", "SELECT passport FROM patients"),
}
MADE_UP_ID = f"[{''.join(prefix for prefix, _ in _KINDS.values())}]-[0-9a-f]{{{ID_LENGTH}}}"


def load_key(path: Path) -> bytes:
    """Read the secret key, creating it on first use. Losing it means new IDs on the next run."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Only the first of two runs that start together creates it. Readable by the owner only, where the system supports it.
    with suppress(FileExistsError), open(path, "x", encoding="ascii", opener=partial(os.open, mode=0o600)) as file:
        file.write(secrets.token_hex(32))
    path.chmod(0o600)  # also when the file was copied here with wider permissions
    key = path.read_text(encoding="ascii").strip()
    if len(key) < 32:
        raise ValueError(f"The key file {path.name} is too short to be a key; delete it to create a new one")
    return key.encode("ascii")


def _keyed_hash(key: bytes, namespace: str, value: str) -> str:
    return hmac.digest(key, f"{namespace}:{value}".encode(), "sha256").hex()


def made_up_id(key: bytes, kind: str, original: str) -> str:
    # Keyed, because a plain hash of an SSN can be undone by hashing every possible SSN.
    return f"{_KINDS[kind][0]}-{_keyed_hash(key, kind, original)[:ID_LENGTH]}"


def dataset_id(key: bytes, fingerprints: list[str]) -> str:
    """The same files, rules and key give the same ID, so a new run continues the question history of the last one."""
    return _keyed_hash(key, "dataset", " ".join(fingerprints))[:ID_LENGTH]


def shift_days(key: bytes, original_id: str) -> int:
    """Between 1 and MAX_SHIFT_DAYS days, earlier or later. Its own namespace, so an ID reveals nothing about it."""
    step = int(_keyed_hash(key, "date shift", original_id)[:16], 16) % (2 * MAX_SHIFT_DAYS)
    return step - MAX_SHIFT_DAYS if step < MAX_SHIFT_DAYS else step - MAX_SHIFT_DAYS + 1


def build_id_tables(db: duckdb.DuckDBPyConnection, key: bytes, shift: bool) -> None:
    """Create made_up(kind, original, id) and shifts(id, days). Blanks get no ID, so they stay blank."""
    db.execute("CREATE TABLE made_up (kind VARCHAR, original VARCHAR, id VARCHAR)").fetchall()
    for kind, (_, query) in _KINDS.items():
        originals = [row[0] for row in db.execute(f"SELECT DISTINCT x FROM ({query}) t(x) WHERE x IS NOT NULL").fetchall()]
        ids = [made_up_id(key, kind, original) for original in originals]
        if len(set(ids)) != len(ids):
            raise ValueError(f"Two {kind} IDs collided; raise ID_LENGTH in config.py")
        db.execute("INSERT INTO made_up SELECT ?, unnest(?::VARCHAR[]), unnest(?::VARCHAR[])", [kind, originals, ids]).fetchall()
    patients = [row[0] for row in db.execute("SELECT id FROM patients").fetchall()]
    db.execute(
        "CREATE TABLE shifts AS SELECT unnest(?::VARCHAR[]) AS id, unnest(?::INTEGER[]) AS days",
        [patients, [shift_days(key, p) if shift else 0 for p in patients]],
    ).fetchall()
