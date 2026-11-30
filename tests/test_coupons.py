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
