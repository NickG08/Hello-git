from datetime import date

from kzbonds import ratings


def _by(*rows, key=("KASE", "Issuer")):
    return {key: list(rows)}


def _r(agency, rating, d, scope="issuer", status="active", tickers=None, expected=False):
    return {
        "agency": agency,
        "rating": rating,
        "date": d,
        "scope": scope,
        "status": status,
        "tickers": tickers,
        "expected": expected,
        "outlook": "Стабильный",
        "source": "https://kase.kz/x",
    }


AS_OF = date(2026, 11, 30)


def _bond(*rows, ticker="T1"):
    return ratings.for_bond("KASE", "Issuer", ticker, AS_OF, _by(*rows))


def test_middle_of_three_lower_of_two_only_one():
    assert ratings.composite([12, 13, 11]) == 12
    assert ratings.composite([12, 13]) == 12
    assert ratings.composite([9]) == 9
    assert ratings.composite([]) is None


def test_moodys_is_compared_on_the_same_scale():
    # QazaqGaz: S&P BBB-, Moody's Baa2, Fitch BB+ (old) -> the old Fitch is left out, lower of two is BBB-.
    info = _bond(_r("S&P", "BBB-", "2026-09-08"), _r("Moody's", "Baa2", "2026-03-02"), _r("Fitch", "BB+", "2025-02-04"))
    assert info["rating_letter"] == "BBB-" and not info["rating_only_old"]
    assert [c["agency"] for c in info["rating_cell"]] == ["S&P", "Moody's", "Fitch"]
    assert [c["old"] for c in info["rating_cell"]] == [False, False, True]


def test_rating_of_the_bond_wins_over_the_issuer_rating():
    info = _bond(_r("Fitch", "B", "2026-05-01"), _r("Fitch", "BBB", "2026-04-01", scope="issue", tickers=["T1"]))
    assert info["rating_cell"] == [
        {"agency": "Fitch", "rating": "BBB", "old": False, "date": "2026-04-01", "scope": "выпуска"}
    ]
    other = _bond(
        _r("Fitch", "B", "2026-05-01"), _r("Fitch", "BBB", "2026-04-01", scope="issue", tickers=["T1"]), ticker="T2"
    )
    assert other["rating_letter"] == "B" and len(other["ratings"]) == 1


def test_only_old_ratings_still_count_but_are_flagged():
    info = _bond(_r("Fitch", "B", "2019-10-21"))
    assert info["rating_letter"] == "B" and info["rating_only_old"]
    assert info["ratings"][0]["state"] == "старый"


def test_withdrawn_and_expected_stay_in_the_card_only():
    info = _bond(_r("S&P", None, "2026-01-22", status="withdrawn"), _r("Moody's", "Baa1", "2026-10-23", expected=True))
    assert info["rating_cell"] == [] and info["rating_score"] is None
    assert [c["state"] for c in info["ratings"]] == ["отозван", "ожидаемый"]


def test_fifteen_months_boundary_and_month_only_dates():
    assert _bond(_r("Fitch", "BB", "2025-08-30"))["ratings"][0]["state"] == "действующий"
    assert _bond(_r("Fitch", "BB", "2025-08-29"))["ratings"][0]["state"] == "старый"
    assert _bond(_r("Fitch", "BB", "2025-08"))["ratings"][0]["state"] == "действующий"
    assert _bond(_r("Fitch", "BB", None))["ratings"][0]["state"] == "действующий"


def test_shipped_file_matches_known_issuers():
    by = ratings.load()
    assert ("KASE", "Казахстанский электролизный завод") in by
    info = ratings.for_bond("KASE", "Казахстанский электролизный завод", "KASAb1", AS_OF, by)
    assert info["rating_cell"][0]["rating"] == "Baa1" and info["rating_cell"][0]["scope"] == "выпуска"
    # Moody's deposit ratings are not used: Halyk has S&P and Fitch only.
    halyk = ratings.for_bond("AIX", 'Joint Stock Company "Halyk Bank of Kazakhstan"', "HSBK1.0527", AS_OF, by)
    assert [c["agency"] for c in halyk["rating_cell"]] == ["S&P", "Fitch"]


def _cell(agency, rating, state="действующий", day="2026-06-01"):
    return {"agency": agency, "rating": rating, "state": state, "date": day}


def test_why_explains_the_sort_value_in_words():
    three = [_cell("S&P", "BBB-"), _cell("Moody's", "Baa2"), _cell("Fitch", "BB+")]
    assert ratings.why(three, ratings.score("BBB-")) == (
        "В сортировке: BBB- — средний из трёх (S&P BBB-, Moody's Baa2 ≈ BBB, Fitch BB+)."
    )
    mixed = [_cell("Moody's", "Baa2", "старый"), _cell("Fitch", "BBB-")]
    assert ratings.why(mixed, ratings.score("BBB-")) == (
        "В сортировке: BBB- — единственный действующий рейтинг (Fitch BBB-). Старые не учитываются: Moody's Baa2 ≈ BBB."
    )
    only_old = [_cell("Moody's", "Baa1", "старый", "2025-05-30")]
    assert ratings.why(only_old, ratings.score("BBB+")) == (
        "В сортировке: BBB+ — единственный рейтинг, старый (Moody's Baa1 ≈ BBB+ от 30.05.2025)."
    )
    assert ratings.why([], None).startswith("Действующих рейтингов нет")
