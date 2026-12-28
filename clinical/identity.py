"""Find people's details inside text. Used to clean text, and again to attack our own output."""

from __future__ import annotations

import re
from collections.abc import Iterable

REDACTED = "[removed]"

_WORD = re.compile(r"[^\W_]+")
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_ANY_DATE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?"
    rf"|\b\d{{1,2}}([/-])\d{{1,2}}\1\d{{4}}\b|\b\d{{1,2}} {_MONTH},? \d{{4}}\b|\b{_MONTH} \d{{1,2}},? \d{{4}}\b",
    re.IGNORECASE,
)
_ANY_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# (617) 555-0100, 617-555-0100, 1.617.555.0100, or any number that starts with + and a country code.
_ANY_PHONE = re.compile(
    r"(?<![\w.+-])(?:(?:1[ .-])?(?:\(\d{3}\) ?|\d{3}[ .-])\d{3}[ .-]\d{4}|\+\d{1,3}(?:[ .()-]{0,2}\d){7,12})(?![\w-])"
)
_ANY_UUID = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.IGNORECASE)
_ANY_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")

# "Dr. Jane Doe": people who are not in patients.csv can only be recognised by a title. Capitals matter: "MS" is a disease.
_ANY_TITLE = re.compile(r"\b(?:Dr|Mr|Mrs|Ms|Prof)\b\.? ?[A-Z][\w'-]+(?: [A-Z]\.)?(?: [A-Z][\w'-]+)?")

Match = tuple[str, int, int]  # what it is, start, end


def _words(text: str) -> tuple[str, ...]:
    return tuple(word.lower() for word in _WORD.findall(text))


def own_details(names: Iterable[str | None], places: Iterable[str | None]) -> set[str]:
    """Ordinary words, such as "Rose" or "Reading", that are only cut out of that person's own records."""
    words = {word for name in names for word in _words(name or "") if len(word) >= 3}
    return words | {" ".join(_words(place)) for place in places if place and len(place) >= 4 and _words(place)}


class IdentityFinder:
    """Searches a text for thousands of known details at once, ignoring case and punctuation."""

    def __init__(self) -> None:
        self._by_first_word: dict[str, dict[tuple[str, ...], str]] = {}
        self._run_together: dict[str, dict[str, str]] = {}

    def add(self, kind: str, value: str | None) -> None:
        words = _words(value or "")
        joined = "".join(words)
        if len(joined) >= 4:  # shorter fragments would match by chance
            self._by_first_word.setdefault(words[0], {})[words] = kind
        if len(joined) >= 8 and not joined.isdigit():  # digits alone could match by chance
            self._run_together.setdefault(joined[:6], {})[joined] = kind

    def add_person(
        self,
        patient_id: str | None,
        ssn: str | None,
        licence: str | None,
        passport: str | None,
        first: str | None,
        last: str | None,
        maiden: str | None,
        street: str | None,
        middle: str | None = None,
        city: str | None = None,
        state: str | None = None,
        county: str | None = None,
        zip_code: str | None = None,
    ) -> None:
        self.add("patient ID", patient_id)
        self.add("SSN", ssn)
        self.add("SSN", (ssn or "").replace("-", ""))
        self.add("driver's licence", licence)
        self.add("passport", passport)
        self.add("address", street)
        # A town alone does not point to anyone, but a street or a ZIP code with its town does.
        for area in ((city,), (city, zip_code), (city, state, zip_code), (city, county, zip_code)):
            if all(area):
                if street:
                    self.add("address", " ".join([street, *map(str, area)]))
                if len(area) > 1:
                    self.add("address", " ".join(map(str, area)))
        for surname in (last, maiden):
            if first and surname:
                self.add("name", f"{first} {surname}")
                self.add("name", f"{surname} {first}")
                if middle:
                    for between in (middle, middle[0]):
                        self.add("name", f"{first} {between} {surname}")
                        self.add("name", f"{surname} {first} {between}")
        # "Testname123" can only be a name. "Rose" can be a word, so alone it is not proof of a leak.
        for name in (first, middle, last, maiden):
            if name and any(ch.isdigit() for ch in name):
                self.add("name", name)

    def find(self, text: str, own: Iterable[str] = (), dates: bool = True) -> list[Match]:
        """``own`` holds details, from own_details(), that only matter in this patient's records."""
        patterns = [("ID", _ANY_UUID), ("SSN", _ANY_SSN), ("email", _ANY_EMAIL), ("phone", _ANY_PHONE), ("name", _ANY_TITLE)] + (
            [("date", _ANY_DATE)] if dates else []
        )
        found = [(kind, m.start(), m.end()) for kind, pattern in patterns for m in pattern.finditer(text)]
        private = [tuple(detail.split()) for detail in own]
        tokens = [(m.group().lower(), m.start(), m.end()) for m in _WORD.finditer(text)]
        for i, (word, start, _) in enumerate(tokens):
            details = [*self._by_first_word.get(word, {}).items(), *((d, "own detail") for d in private if d[0] == word)]
            for words, kind in details:
                window = tokens[i : i + len(words)]
                if tuple(token[0] for token in window) == words:
                    found.append((kind, start, window[-1][2]))
        return found

    def find_run_together(self, text: str) -> str | None:
        """Catch details written without their spaces or dashes, such as "JaneExample"."""
        joined = "".join(_words(text))
        for start in range(len(joined) - 7):
            for detail, kind in self._run_together.get(joined[start : start + 6], {}).items():
                if joined.startswith(detail, start):
                    return kind
        return None

    def redact(self, text: str, own: Iterable[str] = ()) -> str:
        """Replace every detail found. Text that still hides one is removed completely."""
        result, position = "", 0
        for _, start, end in sorted(self.find(text, own), key=lambda match: match[1:]):
            if start >= position:
                result += text[position:start] + REDACTED
            position = max(position, end)
        result += text[position:]
        return REDACTED if self.find_run_together(result) else result
