"""
Coupon payments for the bond card: dates, rate, amount per bond and whether
the payment is confirmed.

Sources:
  KASE  the exchange's coupon schedule (/api/instruments/coupon-payments/T):
        payment dates and rate for every period since the bond was listed on
        KASE; no amounts and no "paid" mark. Issuers report each payment in
        the KASE news ("…выплатило седьмой купон по облигациям … (T). Сумма
        выплаты составила …") - that is the confirmation.
  AIX   the coupon schedule AIX publishes (cached by kzbonds.sources.aix in
        aix_profiles_cache.json). AIX has no payment confirmations we can
        read, so past AIX coupons are "по графику".

The amount is our calculation from the rate and the face value; exchanges do
not publish it per bond (KASE news give the total for the issue).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import urllib.parse
from datetime import date, datetime, timedelta

import aiohttp

from kzbonds import config

logger = logging.getLogger("kzbonds.coupons")

SCHEDULE_URL = "https://kase.kz/api/instruments/coupon-payments/{ticker}?language=ru"
NEWS_URL = "https://kase.kz/api/news/?"
CACHE_FILE = config.DATA_DIR / "kase_coupons_cache.json"
# The cache keeps KASE reports already parsed. Raise this when the parsing rules
# change, so a server re-reads the reports instead of keeping the old reading.
PARSER_VERSION = 2
SCHEDULE_HOURS = 24
NEWS_HOURS = 6

# Statuses as the page shows them.
PAID, SCHEDULED, UPCOMING, MISSED = "выплачен", "по графику", "предстоит", "не выплачен"

_MONTHS = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6, "июл": 7, "август": 8,
           "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12}  # fmt: skip
# Since 2025 KASE writes "выплатило 7-й купон", before that "сообщило о выплате седьмого купона".
_PAID_SUBJECT = re.compile(r"(?:выплатил\w*|о\s+выплате)\s+.*купон", re.I)
_MISSED_SUBJECT = re.compile(r"не\s+выплатил\w*|невыплат|просроч|задерж\w*\s+выплат", re.I)
_PAID_DATE = re.compile(r"(?:выплатил\w*|о\s+выплате)\s+(\d{1,2})\s+([a-zа-яё]+)\s+(\d{4})", re.I)
_AMOUNT = re.compile(
    r"(?:Сумма выплаты составила|выплачено в сумме)\s+([\d\s ,.]+?)\s*(KZT|тенге|доллар\w* США|USD|евро|EUR|(?:китайских\s+)?юан\w*|CNY)",
    re.I,
)
# A payment reported more than this long before the report itself is a typo in
# the report (KMGZe15, 28.04.2026: "выплатило 24 апреля 2025 года"); such a
# report is matched by its publication date instead.
_MAX_REPORT_DELAY_DAYS = 180


# --- fetching (pipeline side) -------------------------------------------------


def _load_cache() -> dict:
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"schedules": {}, "news": {}}


def _save_cache(cache: dict) -> None:
    tmp = CACHE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CACHE_FILE)


def _fresh(entry: dict | None, hours: int, now: datetime) -> bool:
    if not entry or "at" not in entry:
        return False
    try:
        return now - datetime.fromisoformat(entry["at"]) < timedelta(hours=hours)
    except ValueError:
        return False


async def _get_json(session, url):
    for attempt in range(3):
        try:
            timeout = aiohttp.ClientTimeout(total=config.REQUEST_TIMEOUT)
            async with session.get(url, timeout=timeout) as resp:
                return await resp.json() if resp.status == 200 else None
        except Exception:
            await asyncio.sleep(0.6 * (attempt + 1))
    return None


def _news_item(n: dict) -> dict | None:
    subject = re.sub(r"\s+", " ", n.get("subject") or "")  # older KASE subjects carry line breaks
    if "купон" not in subject.lower():
        return None
    body = re.sub(r"\s+", " ", n.get("body") or "")
    if _MISSED_SUBJECT.search(subject):
        kind = "missed"
    elif _PAID_SUBJECT.search(subject):
        kind = "paid"
    else:
        return None
    paid = None
    m = _PAID_DATE.search(body)
    if m:
        word = m.group(2).lower().replace("o", "о")  # KASE sometimes types a Latin "o" in "oктября"
        month = next((v for k, v in _MONTHS.items() if word.startswith(k)), None)
        if month:
            try:
                paid = date(int(m.group(3)), month, int(m.group(1))).isoformat()
            except ValueError:
                paid = None
    published = (n.get("create_datetime") or "")[:10]
    wrong_date = None
    if paid and published and (date.fromisoformat(published) - date.fromisoformat(paid)).days > _MAX_REPORT_DELAY_DAYS:
        paid, wrong_date = None, paid
    amount = _AMOUNT.search(body)
    return {
        "kind": kind,
        "paid": paid,
        "published": published,
        "wrong_date": wrong_date,
        "total": (amount.group(1).strip() + " " + amount.group(2)) if amount else None,
        "id": n.get("id"),
    }


async def _refresh_kase(tickers: list[str]) -> None:
    cache = _load_cache()
    now = datetime.now()
    need_sched = [t for t in tickers if not _fresh(cache["schedules"].get(t), SCHEDULE_HOURS, now)]
    if cache.get("parser") != PARSER_VERSION:
        need_news = list(tickers)  # parsed with older rules: read them again
    else:
        need_news = [t for t in tickers if not _fresh(cache["news"].get(t), NEWS_HOURS, now)]
    if not need_sched and not need_news:
        return
    semaphore = asyncio.Semaphore(config.MAX_CONCURRENT_REQUESTS)

    async def schedule(session, t):
        async with semaphore:
            rows = await _get_json(session, SCHEDULE_URL.format(ticker=t))
        if isinstance(rows, list):
            cache["schedules"][t] = {"at": now.isoformat(), "rows": rows}

    async def news(session, t):
        query = urllib.parse.urlencode({"language": "ru", "search": t, "per_page": 100})
        async with semaphore:
            data = await _get_json(session, NEWS_URL + query)
        if isinstance(data, dict):
            pattern = re.compile(r"\(" + re.escape(t) + r"[,)]")
            items = [
                _news_item(n)
                for n in data.get("results", [])
                if pattern.search(re.sub(r"\s+", "", n.get("subject") or ""))
            ]
            cache["news"][t] = {"at": now.isoformat(), "items": [i for i in items if i]}

    async with aiohttp.ClientSession(trust_env=True) as session:
        await asyncio.gather(*[schedule(session, t) for t in need_sched], *[news(session, t) for t in need_news])
    if need_news:
        cache["parser"] = PARSER_VERSION
    _save_cache(cache)
    logger.info("KASE coupons: %d schedules, %d news lists refreshed", len(need_sched), len(need_news))


def has_data() -> bool:
    """False on a fresh server, before the first refresh has saved any KASE schedules,
    and when the saved reports were parsed with older rules."""
    cache = _load_cache()
    return bool(cache.get("schedules")) and cache.get("parser") == PARSER_VERSION


def refresh(kase_tickers: list[str]) -> None:
    """Called by the pipeline after a run. A failure keeps the previous cache."""
    try:
        asyncio.run(_refresh_kase(sorted(set(kase_tickers))))
    except Exception as exc:
        logger.warning("KASE coupon data not refreshed: %s", exc)


# --- the card (page side) -------------------------------------------------------


def _d(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _months_back(day: date, months: int) -> date:
    """The same day `months` earlier (the last day of the month when it has fewer days)."""
    y, m = divmod(day.month - 1 - months, 12)
    year, month = day.year + y, m + 1
    for d in (day.day, 30, 29, 28):
        try:
            return date(year, month, d)
        except ValueError:
            continue
    raise ValueError(day)


def _amount(face, rate, days, basis, freq):
    if face is None or rate is None:
        return None
    basis = str(basis or "")
    if "365" in basis and "ACT/ACT" not in basis and days:
        return face * rate / 100 * days / 365
    if freq:
        return face * rate / 100 / freq
    return face * rate / 100 * days / 360 if days else None


def for_bond(record: dict, as_of: date, kase_cache: dict, aix_details: dict) -> dict:
    """Coupon rows for one bond, oldest first: [date, rate, amount, status, paid date, KASE news id, total],
    plus [report date, date in the report is wrong] when a paid coupon's report has no usable date."""
    kind = record.get("bond_kind") or ""
    face = record.get("face_value")
    per = "облигацию"
    if face == 1 and record.get("lot_size"):
        face, per = face * float(record["lot_size"]), f"лот ({int(float(record['lot_size'])):,})".replace(",", " ")
    freq = record.get("coupon_freq")
    floating = "плавающ" in kind.lower()
    capitalised = "капитализ" in kind.lower()

    periods = []  # (payment date, rate, period start)
    if record.get("exchange") == "KASE":
        rows = (kase_cache.get("schedules", {}).get(record["ticker"]) or {}).get("rows") or []
        # The first listed period starts one coupon period before its payment date.
        step = round(12 / freq) if freq else None
        prev = None
        for r in rows:
            pay = _d(r.get("start_date"))
            if pay:
                start = prev or (_months_back(pay, step) if step else None)
                periods.append((pay, r.get("total_rate") if r.get("total_rate") is not None else r.get("rate"), start))
                prev = pay
    else:
        for r in aix_details.get(record["ticker"]) or []:
            pay = _d(r.get("payment_commencement_date"))
            if pay:
                periods.append((pay, r.get("coupon_rate"), _d(r.get("coupon_date") or r.get("commencement_date"))))
    periods.sort()

    news = (kase_cache.get("news", {}).get(record["ticker"]) or {}).get("items") or []
    rows = []
    for pay, rate, start in periods:
        future = pay > as_of
        rate_out = None if (future and floating) else rate
        days = (pay - start).days if start else None
        amount = None if capitalised else _amount(face, rate_out, days, record.get("day_count_basis"), freq)
        rows.append([pay.isoformat(), rate_out, round(amount, 4) if amount is not None else None,
                     UPCOMING if future else SCHEDULED, None, None, None])  # fmt: skip

    # No KASE schedule, but the issuer reports payments: show the reported ones.
    if not rows and record.get("exchange") == "KASE":
        for item in sorted(news, key=lambda i: i.get("paid") or i.get("published") or ""):
            when = item.get("paid") or item.get("published")
            if not when:
                continue
            if item["kind"] == "missed":
                rows.append([when, None, None, MISSED, None, item.get("id"), None])
            else:
                rate = record.get("coupon_rate")
                amount = None if capitalised else _amount(face, rate, None, "360", freq)
                rows.append([when, rate, round(amount, 4) if amount is not None else None, PAID,
                             item.get("paid"), item.get("id"), item.get("total")])  # fmt: skip
        return {"coupons": rows, "coupon_per": per, "coupon_source": "news"}

    # Match each KASE payment report to the scheduled date it belongs to. Issuers
    # sometimes pay a few days early (IDFRpp2 on 03.04.2026 for 09.04.2026); for
    # monthly coupons the early window stays short so a late report is not taken
    # for the next month's coupon.
    early = 15 if freq and freq <= 4 else 5
    for item in news:
        when = _d(item.get("paid")) or _d(item.get("published"))
        if not when:
            continue
        best = None
        for row in rows:
            if row[3] == PAID and row[5] != item.get("id"):
                continue  # already confirmed by another report
            gap = (when - _d(row[0])).days
            if -early <= gap <= 25 and (best is None or abs(gap) < abs((when - _d(best[0])).days)):
                best = row
        if best is None:
            continue
        if item["kind"] == "missed":
            best[3] = MISSED
        elif best[3] != MISSED:
            best[3], best[4], best[5], best[6] = PAID, item.get("paid"), item.get("id"), item.get("total")
            if not item.get("paid"):  # no usable date in the report: show when it was published
                best[7:] = [item.get("published"), bool(item.get("wrong_date"))]
    return {"coupons": rows, "coupon_per": per, "coupon_source": "schedule"}


def load_inputs() -> tuple[dict, dict]:
    """The cached schedules and news (KASE) and coupon details (AIX)."""
    kase_cache = _load_cache()
    try:
        aix = json.loads(config.AIX_CACHE_FILE.read_text(encoding="utf-8")).get("coupon_details", {})
    except Exception:
        aix = {}
    return kase_cache, aix
