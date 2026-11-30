from datetime import date

from kzbonds import coupons


def _news(subject, body, nid=1, published="2026-10-22T10:00:00"):
    return {"subject": subject, "body": body, "id": nid, "create_datetime": published}


def test_payment_report_parsed_from_kase_news():
    item = coupons._news_item(
        _news(
            'ТОО "МФО "Jet Finance" выплатило 17-й купон по облигациям KZ2P00013204 (MFMOb26)',
            "ТОО выплатило 20 oктября 2026 года семнадцатый купон. Сумма выплаты составила 58 750 000,00 KZT.",
        )
    )
    # "oктября" has a Latin "o", as KASE sometimes types it.
    assert item == {
        "kind": "paid",
        "paid": "2026-10-20",
        "published": "2026-10-22",
        "wrong_date": None,
        "total": "58 750 000,00 KZT",
        "id": 1,
    }


def test_subject_with_line_break_still_counts_as_payment():
    item = coupons._news_item(_news("ТОО выплатило пятый \nкупон по облигациям KZ2P00013204 (MFMOb26)\n", ""))
    assert item["kind"] == "paid"


def test_missed_payment_and_unrelated_news():
    assert coupons._news_item(_news("ТОО не выплатило купон по облигациям (XXXXb1)", ""))["kind"] == "missed"
    assert coupons._news_item(_news("С 16 мая на KASE открываются торги облигациями (MFMOb26)", "")) is None


def _record(**kw):
    base = {"exchange": "KASE", "ticker": "TSTb1", "bond_kind": "Купонная фиксированная", "face_value": 1000.0,
            "coupon_freq": 2, "day_count_basis": "30/360", "lot_size": None}  # fmt: skip
    base.update(kw)
    return base


def test_schedule_rows_matched_to_reports():
    cache = {
        "schedules": {
            "TSTb1": {
                "rows": [
                    {"start_date": "2026-03-01", "rate": 10.0},
                    {"start_date": "2026-09-01", "rate": 10.0},
                    {"start_date": "2027-03-01", "rate": 10.0},
                ]
            }
        },
        "news": {
            "TSTb1": {
                "items": [{"kind": "paid", "paid": "2026-09-03", "published": "2026-09-04", "total": None, "id": 7}]
            }
        },
    }
    out = coupons.for_bond(_record(), date(2026, 11, 30), cache, {})
    rows = out["coupons"]
    assert [r[3] for r in rows] == [coupons.SCHEDULED, coupons.PAID, coupons.UPCOMING]
    assert rows[1][4:6] == ["2026-09-03", 7]
    assert rows[1][2] == 50.0  # 1000 x 10% / 2
    assert out["coupon_source"] == "schedule"


def test_face_of_one_is_shown_per_lot():
    cache = {"schedules": {"TSTb1": {"rows": [{"start_date": "2027-03-01", "rate": 12.0}]}}, "news": {}}
    out = coupons.for_bond(_record(face_value=1.0, lot_size=1000, coupon_freq=12), date(2026, 11, 30), cache, {})
    assert out["coupon_per"] == "лот (1 000)"
    assert out["coupons"][0][2] == 10.0


def test_first_listed_period_on_365_basis_counts_days():
    # 30.12.2025 - 30.06.2026 is 182 days: 1000 x 3.8% x 182 / 365.
    cache = {"schedules": {"TSTb1": {"rows": [{"start_date": "2026-06-30", "rate": 3.8}]}}, "news": {}}
    rec = _record(day_count_basis="365", coupon_freq=2)
    out = coupons.for_bond(rec, date(2026, 11, 30), cache, {})
    assert out["coupons"][0][2] == round(1000 * 0.038 * 182 / 365, 4)


def test_report_with_a_wrong_year_is_matched_by_its_publication_date():
    # KMGZe15, 28.04.2026: the report says "24 апреля 2025 года" for the 2026 coupon.
    item = coupons._news_item(
        _news(
            "КМГ выплатило 16-й купон по международным облигациям XS1807299331 (KMGZe15)",
            "выплатило 24 апреля 2025 года 16-е купонное вознаграждение. "
            "Сумма выплаты составила 39 847 734,38 доллара США.",
            nid=9,
            published="2026-04-28T10:00:00",
        )
    )
    assert item["paid"] is None and item["total"] == "39 847 734,38 доллара США"
    cache = {
        "schedules": {
            "TSTb1": {"rows": [{"start_date": "2025-04-24", "rate": 5.75}, {"start_date": "2026-04-24", "rate": 5.75}]}
        },  # fmt: skip
        "news": {
            "TSTb1": {
                "items": [
                    {"kind": "paid", "paid": "2025-04-24", "published": "2025-04-25", "total": None, "id": 8},
                    item,
                ]
            }
        },  # fmt: skip
    }
    rows = coupons.for_bond(_record(), date(2026, 11, 30), cache, {})["coupons"]
    assert [(r[3], r[5]) for r in rows] == [(coupons.PAID, 8), (coupons.PAID, 9)]


def test_amount_in_other_word_forms():
    for text, total in [("6 624 доллара США", "6 624 доллара США"), ("35 927 доллар США", "35 927 доллар США"),
                        ("4 268 547,95 китайских юаней", "4 268 547,95 китайских юаней")]:  # fmt: skip
        item = coupons._news_item(_news("ТОО выплатило купон (XXb1)", f"Сумма выплаты составила {text}."))
        assert item["total"] == total


def test_report_in_the_wording_used_before_2025():
    item = coupons._news_item(
        _news(
            'АО "КазМунайГаз" сообщило о выплате 13-го купона по своим международным облигациям XS1807299331 (KMGZe15)',
            "сообщило Казахстанской фондовой бирже (KASE) о выплате 24 октября 2024 года 13-го купонного "
            "вознаграждения. Согласно названному сообщению упомянутое вознаграждение выплачено в сумме "
            "47 812 500 долларов США.",
            published="2024-10-28T10:00:00",
        )
    )
    assert (item["kind"], item["paid"], item["total"]) == ("paid", "2024-10-24", "47 812 500 долларов США")


def test_early_payment_matches_its_quarterly_coupon():
    cache = {
        "schedules": {
            "TSTb1": {"rows": [{"start_date": "2026-01-09", "rate": 3.3}, {"start_date": "2026-04-09", "rate": 3.3}]}
        },  # fmt: skip
        "news": {
            "TSTb1": {
                "items": [{"kind": "paid", "paid": "2026-04-03", "published": "2026-04-13", "total": None, "id": 5}]
            }
        },
    }
    rows = coupons.for_bond(_record(coupon_freq=4), date(2026, 11, 30), cache, {})["coupons"]
    assert [r[3] for r in rows] == [coupons.SCHEDULED, coupons.PAID]


def test_coupon_with_a_wrong_report_date_shows_when_the_report_was_published():
    item = coupons._news_item(
        _news(
            "КМГ выплатило 16-й купон (KMGZe15)",
            "выплатило 24 апреля 2025 года купон.",
            nid=9,
            published="2026-04-28T10:00:00",
        )  # fmt: skip
    )
    assert item["wrong_date"] == "2025-04-24"
    cache = {
        "schedules": {"TSTb1": {"rows": [{"start_date": "2026-04-24", "rate": 5.75}]}},
        "news": {"TSTb1": {"items": [item]}},
    }
    row = coupons.for_bond(_record(), date(2026, 11, 30), cache, {})["coupons"][0]
    assert row[3:] == [coupons.PAID, None, 9, None, "2026-04-28", True]


def test_reports_parsed_with_older_rules_are_read_again(tmp_path, monkeypatch):
    import json

    cache_file = tmp_path / "cache.json"
    monkeypatch.setattr(coupons, "CACHE_FILE", cache_file)
    cache_file.write_text(json.dumps({"schedules": {"TSTb1": {"rows": []}}, "news": {}}), encoding="utf-8")
    assert not coupons.has_data()  # no parser version: saved by the old code
    cache_file.write_text(
        json.dumps({"schedules": {"TSTb1": {"rows": []}}, "news": {}, "parser": coupons.PARSER_VERSION}),
        encoding="utf-8",
    )
    assert coupons.has_data()
