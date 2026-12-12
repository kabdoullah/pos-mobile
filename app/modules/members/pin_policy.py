"""Robustesse des PIN de membre (ADR-0020, §6.4 du document de conception).

Fonction pure : l'app en garde une copie, couverte par les mêmes cas de test.
Un PIN fait exactement 6 chiffres (contrôlé par le schéma). Règles R1 à R6,
environ 0,6 % des combinaisons refusées ; une date de naissance d'une autre
année reste acceptée (§6.4, « Ce qui reste autorisé »).
"""

from datetime import date, timedelta
from enum import StrEnum
from functools import lru_cache
from itertools import pairwise

PIN_LENGTH = 6
PIN_PATTERN = r"^[0-9]{6}$"


class PinWeakness(StrEnum):
    """Motif de refus d'un PIN (champ `details.reason` de 422 PIN_TOO_WEAK)."""

    REPEATED = "repeated"
    SEQUENCE = "sequence"
    PATTERN = "pattern"
    COMMON = "common"
    PREDICTABLE_DATE = "predictable_date"


# R4 : PIN très fréquents non couverts par R1 à R3 (claviers, croix, suites usuelles).
_COMMON = frozenset(
    {
        "159753", "147258", "789456", "357159", "753951", "951753", "258369",
        "963852", "741852", "852963", "147852", "369258", "123654", "456789",
        "789123", "456123", "321654", "654987", "102030", "112358", "142536",
        "147369", "159357", "246810", "135790", "246802", "000007", "100000",
        "200000", "111000", "999000", "123000", "000123", "520131", "131420",
    }
)  # fmt: skip


def _is_sequence(pin: str) -> bool:
    steps = {int(b) - int(a) for a, b in pairwise(pin)}
    return steps in ({1}, {-1})


def _is_pattern(pin: str) -> bool:
    return (
        pin == pin[:2] * 3  # ABABAB
        or pin == pin[:3] * 2  # ABCABC
        or (pin[0] == pin[1] and pin[2] == pin[3] and pin[4] == pin[5])  # AABBCC
        or pin == pin[::-1]  # ABCCBA
    )


@lru_cache(maxsize=4)
def _predictable_dates(today: date) -> frozenset[str]:
    """R5 : dates de l'année en cours et de la précédente (JJMMAA, AAMMJJ, MMJJAA)."""
    found: set[str] = set()
    day = date(today.year - 1, 1, 1)
    end = date(today.year, 12, 31)
    while day <= end:
        dd, mm, yy = f"{day.day:02d}", f"{day.month:02d}", f"{day.year % 100:02d}"
        found.update((dd + mm + yy, yy + mm + dd, mm + dd + yy))
        day += timedelta(days=1)
    return frozenset(found)


def _is_symbolic_day(pin: str) -> bool:
    """R6 : 1er janvier et 31 décembre, quelle que soit l'année."""
    return pin[:4] in ("0101", "3112") or pin[2:] in ("0101", "1231")


def pin_weakness(pin: str, today: date) -> PinWeakness | None:
    """Motif de refus du PIN, ou None s'il est accepté. `today` : horloge du serveur."""
    if len(set(pin)) == 1:
        return PinWeakness.REPEATED
    if _is_sequence(pin):
        return PinWeakness.SEQUENCE
    if _is_pattern(pin):
        return PinWeakness.PATTERN
    if pin in _COMMON:
        return PinWeakness.COMMON
    if _is_symbolic_day(pin) or pin in _predictable_dates(today):
        return PinWeakness.PREDICTABLE_DATE
    return None
