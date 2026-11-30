"""
Credit ratings for the page, from the hand-checked list in ratings.json.

Rules agreed for the page:
  - international scale; the same agency's national-scale rating goes alongside;
  - a rating of the bond itself wins over the issuer's rating from the same agency;
  - Moody's deposit ratings are not used (they are not in the file);
  - a rating not confirmed for more than STALE_MONTHS months is shown as old, with its date;
  - withdrawn and suspended ratings are shown in the card only;
  - expected ratings ("(P)", "EXP") are shown in the card only.

One rating per bond for sorting, as Bloomberg, J.P. Morgan and
MSCI indices do: the middle of three, the lower of two, the only one of one.
Current ratings are used; old ones only when a bond has nothing current.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

RATINGS_PATH = Path(__file__).with_name("ratings.json")
STALE_MONTHS = 15
AGENCY_ORDER = ("S&P", "Moody's", "Fitch")

_SP_FITCH = [
    "AAA",
    "AA+",
    "AA",
    "AA-",
    "A+",
    "A",
    "A-",
    "BBB+",
    "BBB",
    "BBB-",
    "BB+",
    "BB",
    "BB-",
    "B+",
    "B",
    "B-",
    "CCC+",
    "CCC",
    "CCC-",
    "CC",
    "C",
]
_MOODYS = [
    "Aaa",
    "Aa1",
    "Aa2",
    "Aa3",
    "A1",
    "A2",
    "A3",
    "Baa1",
    "Baa2",
    "Baa3",
    "Ba1",
    "Ba2",
    "Ba3",
    "B1",
    "B2",
    "B3",
    "Caa1",
    "Caa2",
    "Caa3",
    "Ca",
    "C",
]
# 21 for AAA/Aaa down to 1 for C: a higher score is a better rating.
_SCORE = {r: len(_SP_FITCH) - i for i, r in enumerate(_SP_FITCH)}
_SCORE.update({r: len(_MOODYS) - i for i, r in enumerate(_MOODYS)})


def score(rating: str | None) -> int | None:
    return _SCORE.get((rating or "").strip())


def letter(points: int) -> str:
    """A score in S&P/Fitch notation."""
    return _SP_FITCH[len(_SP_FITCH) - points]


def composite(points: list[int]) -> int | None:
    """Middle of three, lower of two, the only one of one."""
    ordered = sorted(points)
    if not ordered:
        return None
    if len(ordered) == 1:
        return ordered[0]
    if len(ordered) == 2:
        return ordered[0]
    return ordered[len(ordered) // 2] if len(ordered) % 2 else ordered[len(ordered) // 2 - 1]


def _ddmmyyyy(day: str | None) -> str:
    parts = (day or "").split("-")
    return ".".join(reversed(parts)) if day else "дата не найдена"


def _named(c: dict) -> str:
    """ "Moody's Baa2 ≈ BBB": Moody's ratings get their S&P/Fitch equivalent."""
    text = f"{c['agency']} {c['rating']}"
    points = score(c["rating"])
    if c["agency"] == "Moody's" and points:
        text += f" ≈ {letter(points)}"
    return text


def why(cell: list[dict], points: int | None) -> str:
    """Why the bond sorts where it does, in words, from its own ratings."""
    if not points:
        return "Действующих рейтингов нет: при сортировке по рейтингу бумага идёт в конце."
    current = [c for c in cell if c["state"] == "действующий"]
    used = current or cell
    old = not current
    dropped = [c for c in cell if c not in used]
    if len(used) == 1:
        how = "единственный " + ("действующий " if dropped else "") + "рейтинг" + (", старый" if old else "")
        listed = _named(used[0]) + (f" от {_ddmmyyyy(used[0]['date'])}" if old else "")
    else:
        how = ("нижний из двух" if len(used) == 2 else "средний из трёх") + (" старых" if old else "")
        how += " действующих" if dropped else ""
        listed = ", ".join(_named(c) for c in used)
    text = f"В сортировке: {letter(points)} — {how} ({listed})."
    if dropped:
        text += " Старые не учитываются: " + ", ".join(_named(c) for c in dropped) + "."
    return text


def _months_before(day: date, months: int) -> date:
    y, m = divmod(day.month - 1 - months, 12)
    year, month = day.year + y, m + 1
    for d in (day.day, 30, 29, 28):
        try:
            return date(year, month, d)
        except ValueError:
            continue
    raise ValueError(day)


def load(path: Path = RATINGS_PATH) -> dict[tuple[str, str], list[dict]]:
    """Ratings by (exchange, issuer as the exchange writes it)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    by_issuer: dict[tuple[str, str], list[dict]] = {}
    for item in data["issuers"]:
        for key in item["match"]:
            exchange, issuer = key.split("|", 1)
            by_issuer[(exchange, issuer)] = item["ratings"]
    return by_issuer


def for_bond(
    exchange: str, issuer: str, ticker: str, as_of: date, by_issuer: dict[tuple[str, str], list[dict]]
) -> dict:
    """What the page shows for one bond: the card rows, the table cell and the score."""
    rows = by_issuer.get((exchange, issuer), [])
    cutoff = _months_before(as_of, STALE_MONTHS).isoformat()

    card = []
    for r in rows:
        if r.get("tickers") and ticker not in r["tickers"]:
            continue
        if r["status"] == "withdrawn":
            state = "отозван"
        elif r["status"] == "suspended":
            state = "приостановлен"
        elif r.get("expected"):
            state = "ожидаемый"
        elif (r.get("date") or "") < cutoff[: len(r.get("date") or "")]:
            state = "старый"
        else:
            state = "действующий"
        card.append(
            {
                "agency": r["agency"],
                "rating": r.get("rating"),
                "national": r.get("national"),
                "scope": {"issue": "выпуска", "issuer": "эмитента", "sovereign": "страны"}[r["scope"]],
                "outlook": r.get("outlook"),
                "date": r.get("date"),
                "state": state,
                "source": r.get("source"),
                "note": r.get("note"),
            }
        )

    # Per agency: the bond's own rating if it has one, else the issuer's.
    chosen = {}
    for c in card:
        if c["state"] not in ("действующий", "старый") or score(c["rating"]) is None:
            continue
        prev = chosen.get(c["agency"])
        better = (
            prev is None
            or (c["scope"] == "выпуска" and prev["scope"] != "выпуска")
            or (c["scope"] == prev["scope"] and (c["date"] or "") > (prev["date"] or ""))
        )
        if better:
            chosen[c["agency"]] = c
    cell = [chosen[a] for a in AGENCY_ORDER if a in chosen]
    current = [score(c["rating"]) for c in cell if c["state"] == "действующий"]
    old = [score(c["rating"]) for c in cell if c["state"] == "старый"]
    points = composite(current) if current else composite(old)

    order = {a: i for i, a in enumerate(AGENCY_ORDER)}
    card.sort(key=lambda c: (order.get(c["agency"], 9), c["scope"] != "выпуска", c["date"] or ""))
    return {
        "ratings": card,
        "rating_cell": [
            {
                "agency": c["agency"],
                "rating": c["rating"],
                "old": c["state"] == "старый",
                "date": c["date"],
                "scope": c["scope"],
            }
            for c in cell
        ],
        "rating_score": points,
        "rating_letter": letter(points) if points else None,
        "rating_only_old": bool(points) and not current,
        "rating_why": why(cell, points),
    }
