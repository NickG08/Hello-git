"""
Builds the public page from the latest snapshot.

One template (site_template.html) feeds two outputs:

  site      a complete HTML document, served by kzbonds.serve
  artifact  the same page without the document skeleton, the form a Claude
            artifact is published in - used to preview design changes

The template holds the layout, styles and scripts. This module only fills in
the data: the bonds of the latest run, the note, the run id and its time.
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import os
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from kzbonds import analysis, config, coupons, db, ratings

logger = logging.getLogger("kzbonds.site")

TEMPLATE_PATH = Path(__file__).with_name("site_template.html")

# The fields the page reads, in the order they are written to the page.
SITE_COLUMNS = [
    "exchange",
    "ticker",
    "isin",
    "issuer",
    "currency",
    "instrument_type",
    "face_value",
    "face_currency",
    "clean_price",
    "dirty_price",
    "accrued_interest",
    "coupon_rate",
    "coupon_freq",
    "day_count_basis",
    "maturity_date",
    "maturity_note",
    "days_to_maturity",
    "ytm",
    "macaulay_duration",
    "modified_duration",
    "issue_volume",
    "price_quality",
    "price_quality_detail",
    "bond_kind",
    "is_perpetual",
    "last_trade_date",
    "price_age_days",
    "data_note",
    "listing_board",
    "listing_category",
    "listing_list",
    "listing_sector",
    "placement_type",
    "lot_size",
    "listing_date",
    "issue_yield",
    # From kzbonds/ratings.json (see kzbonds.ratings).
    "ratings",
    "rating_cell",
    "rating_score",
    "rating_letter",
    "rating_only_old",
    "rating_why",
    # From kzbonds.coupons (KASE and AIX coupon schedules, KASE payment reports).
    "coupons",
    "coupon_per",
    "coupon_source",
]
_RATING_COLUMNS = SITE_COLUMNS[SITE_COLUMNS.index("ratings") : SITE_COLUMNS.index("coupons")]
_COUPON_COLUMNS = SITE_COLUMNS[SITE_COLUMNS.index("coupons") :]
_ADDED_COLUMNS = _RATING_COLUMNS + _COUPON_COLUMNS

_DATE_COLUMNS = ("maturity_date", "last_trade_date", "listing_date")
_HEAD_END = "</style>\n"
_DOCUMENT = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{share_head}{analytics_head}{head}</head>
<body>
{analytics_body}{body}</body>
</html>
"""

# What a link to the site shows in Telegram, LinkedIn, Facebook and X. The
# schedule is several runs per trading day (config.SCHEDULE_TIMES), not hourly.
_SHARE_HEAD = """<meta name="description" content="Валютные облигации Казахстана на одном экране: ~400 бумаг бирж KASE и AIX, доходность к погашению, дюрация, сроки погашения. Данные обновляются несколько раз в течение торгового дня.">
<meta property="og:type" content="website">
<meta property="og:site_name" content="KZ Bond Monitor">
<meta property="og:title" content="KZ Bond Monitor — валютные облигации Казахстана">
<meta property="og:description" content="~400 бумаг бирж KASE и AIX на одном экране: доходность к погашению, дюрация, сроки погашения. Обновление несколько раз в течение торгового дня.">
<meta property="og:url" content="{url}">
<meta property="og:image" content="{url}static/og-image.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="627">
<meta property="og:locale" content="ru_RU">
<meta name="twitter:card" content="summary_large_image">
"""

# Yandex Metrika counter: the code Metrika gives for the counter (as of
# 13.11.2026), with only the number filled in. Yandex's terms forbid changing
# it beyond the site's own parameters. The page script reads
# window.KZB_METRIKA_ID to send its goals with ym(..., 'reachGoal').
_METRIKA_HEAD = """<script>window.KZB_METRIKA_ID = {id};</script>
<!-- Yandex.Metrika counter -->
<script type="text/javascript">
    (function(m,e,t,r,i,k,a){{
        m[i]=m[i]||function(){{(m[i].a=m[i].a||[]).push(arguments)}};
        m[i].l=1*new Date();
        for (var j = 0; j < document.scripts.length; j++) {{if (document.scripts[j].src === r) {{ return; }}}}
        k=e.createElement(t),a=e.getElementsByTagName(t)[0],k.async=1,k.src=r,a.parentNode.insertBefore(k,a)
    }})(window, document,'script','https://mc.yandex.ru/metrika/tag.js?id={id}', 'ym');

    ym({id}, 'init', {{ssr:true, webvisor:true, clickmap:true, ecommerce:"dataLayer", referrer: document.referrer, url: location.href, accurateTrackBounce:true, trackLinks:true}});
</script>
<!-- /Yandex.Metrika counter -->
"""
_METRIKA_BODY = (
    '<noscript><div><img src="https://mc.yandex.ru/watch/{id}" '
    'style="position:absolute; left:-9999px;" alt="" /></div></noscript>\n'
)


def snapshot_records(df: pd.DataFrame, today: date | None = None) -> list[dict]:
    """Rows of one run as plain values the page's script can read.

    `today` decides which coupons are past and which are coming (tests pass it)."""
    out = pd.DataFrame(index=df.index)
    for col in SITE_COLUMNS:
        if col in _ADDED_COLUMNS:
            continue
        out[col] = df[col] if col in df.columns else None

    for col in _DATE_COLUMNS:
        dates = pd.to_datetime(out[col], errors="coerce")
        out[col] = dates.dt.strftime("%Y-%m-%d").where(dates.notna(), None)

    out["is_perpetual"] = out["is_perpetual"].fillna(False).astype(bool)

    records = out.astype(object).where(out.notna(), None).to_dict(orient="records")
    stamp = _snapshot_time(df) if "fetched_at" in df.columns else None
    as_of = stamp.date() if stamp is not None else datetime.now(UTC).date()
    by_issuer = ratings.load()
    kase_coupons, aix_coupons = coupons.load_inputs()
    today = today or datetime.now(ZoneInfo(config.SCHEDULE_TZ)).date()
    for record in records:
        record["is_perpetual"] = bool(record["is_perpetual"])
        info = ratings.for_bond(
            record["exchange"] or "", record["issuer"] or "", record["ticker"] or "", as_of, by_issuer
        )
        record.update({col: info[col] for col in _RATING_COLUMNS})
        record.update(coupons.for_bond(record, today, kase_coupons, aix_coupons))
    return [{col: r[col] for col in SITE_COLUMNS} for r in records]


def _snapshot_time(df: pd.DataFrame) -> pd.Timestamp | None:
    stamp = pd.to_datetime(df["fetched_at"], errors="coerce", utc=True).max()
    return stamp if pd.notna(stamp) else None


def _generated_at(df: pd.DataFrame) -> str:
    """Shown as is when the page script cannot convert it to local time."""
    stamp = _snapshot_time(df)
    return stamp.strftime("%Y-%m-%d %H:%M GMT") if stamp is not None else "—"


def _generated_iso(df: pd.DataFrame) -> str:
    """Read by the page script, which shows it in the viewer's time zone."""
    stamp = _snapshot_time(df)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ") if stamp is not None else ""


def _script_json(value) -> str:
    # "</" would end the <script> element early if it appeared in a string.
    return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")


def _next_runs_script(now: datetime | None) -> str:
    """The coming refresh times (UTC) for the line "следующее обновление" in the header.

    The page is rebuilt after every run, so a week of slots always covers the next one."""
    from kzbonds import scheduler  # imported here: scheduler imports this module

    tz = ZoneInfo(config.SCHEDULE_TZ)
    now = now or datetime.now(tz)
    runs = scheduler.upcoming_runs(now, scheduler.parse_times(config.SCHEDULE_TIMES), tz)
    stamps = [r.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") for r in runs]
    return f"<script>window.KZB_NEXT_RUNS = {json.dumps(stamps)};</script>\n"


def render(df: pd.DataFrame, mode: str = "site", now: datetime | None = None) -> str:
    """The page for one run. mode is "site" or "artifact"; `now` is for tests."""
    if mode not in ("site", "artifact"):
        raise ValueError(f"unknown mode: {mode}")
    if df.empty:
        raise ValueError("no snapshot to build the page from")

    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    page = (
        template.replace("__BONDS_JSON__", _script_json(snapshot_records(df)))
        .replace("__NOTE_JSON__", _script_json(analysis.generate_note(df)))
        .replace("__RUN_ID__", str(df["run_id"].iloc[0]))
        .replace("__GENERATED_AT__", _generated_at(df))
        .replace("__GENERATED_ISO__", _generated_iso(df))
    )
    if mode == "artifact":
        return page

    head, separator, body = page.partition(_HEAD_END)
    if not separator:
        raise ValueError("template has no </style> line to split head from body")
    counter = _metrika_id()
    site_url = config.SITE_URL if config.SITE_URL.endswith("/") else config.SITE_URL + "/"
    return _DOCUMENT.format(
        share_head=_SHARE_HEAD.format(url=html.escape(site_url, quote=True)),
        analytics_head=_next_runs_script(now) + (_METRIKA_HEAD.format(id=counter) if counter else ""),
        analytics_body=_METRIKA_BODY.format(id=counter) if counter else "",
        head=head + separator,
        body=body,
    )


def _metrika_id() -> str | None:
    """The counter number from config, or None when analytics is off or the value is not a number."""
    value = (config.METRIKA_ID or "").strip()
    if not value:
        return None
    if not value.isdigit():
        logger.warning("KZBONDS_METRIKA_ID is not a number (%r) - Metrika left out of the page.", value)
        return None
    return value


def build(out_path: Path | None = None, mode: str = "site") -> Path | None:
    """Write the page for the latest run. Returns None when there is no run yet."""
    df = db.load_latest()
    if df.empty:
        logger.warning("No snapshot yet - page not built.")
        return None

    out_path = Path(out_path) if out_path else config.SITE_INDEX_PATH
    out_path.parent.mkdir(parents=True, exist_ok=True)
    html = render(df, mode=mode)

    # Write next to the target and swap, so a reader never gets half a page.
    fd, tmp_name = tempfile.mkstemp(dir=out_path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(html)
    os.replace(tmp_name, out_path)

    logger.info("Page built from run %s: %s (%d bytes)", df["run_id"].iloc[0], out_path, len(html))
    return out_path


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Build the page from the latest snapshot.")
    parser.add_argument("--mode", choices=("site", "artifact"), default="site")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    result = build(args.out, mode=args.mode)
    print(result if result else "no snapshot")
