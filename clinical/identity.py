"""Find people's details inside text. Used to clean text, and again to attack our own output."""

from __future__ import annotations

import re
from collections.abc import Iterable

REDACTED = "[removed]"

_WORD = re.compile(r"[^\W_]+")
_ANY_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?")
_ANY_UUID = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.IGNORECASE)
_ANY_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")

Match = tuple[str, int, int]  # what it is, start, end


def _words(text: str) -> tuple[str, ...]:
    return tuple(word.lower() for word in _WORD.findall(text))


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
    ) -> None:
        self.add("patient ID", patient_id)
        self.add("SSN", ssn)
        self.add("SSN", (ssn or "").replace("-", ""))
        self.add("driver's licence", licence)
        self.add("passport", passport)
        self.add("address", street)
        for surname in (last, maiden):
            if first and surname:
                self.add("name", f"{first} {surname}")
                self.add("name", f"{surname} {first}")
        # "Testname123" can only be a name. "Rose" can be a word, so alone it is not proof of a leak.
        for name in (first, last, maiden):
            if name and any(ch.isdigit() for ch in name):
                self.add("name", name)

    def find(self, text: str, own_names: Iterable[str | None] = (), dates: bool = True) -> list[Match]:
        patterns = [("ID", _ANY_UUID), ("SSN", _ANY_SSN)] + ([("date", _ANY_DATE)] if dates else [])
        found = [(kind, m.start(), m.end()) for kind, pattern in patterns for m in pattern.finditer(text)]
        own = {word for name in own_names for word in _words(name or "") if len(word) >= 3}
        tokens = [(m.group().lower(), m.start(), m.end()) for m in _WORD.finditer(text)]
        for i, (word, start, end) in enumerate(tokens):
            if word in own:
                found.append(("name", start, end))
            for words, kind in self._by_first_word.get(word, {}).items():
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

    def redact(self, text: str, own_names: Iterable[str | None] = ()) -> str:
        """Replace every detail found. Text that still hides one is removed completely."""
        result, position = "", 0
        for _, start, end in sorted(self.find(text, own_names), key=lambda match: match[1:]):
            if start >= position:
                result += text[position:start] + REDACTED
            position = max(position, end)
        result += text[position:]
        return REDACTED if self.find_run_together(result) else result
