"""Generate a small, fake Google Analytics sessions dataset.

Why this exists
---------------
The real source is BigQuery (`bigquery-public-data.google_analytics_sample`).
Until we have GCP access, this script writes files with the SAME column names,
types and nesting as the query in the project guide (section 4), so every later
step (bronze ingestion, dbt silver/gold, tests, CI) can be built and tested now.
When BigQuery access arrives, only the extract step changes.

What it writes
--------------
One Parquet file per day, named like the BigQuery daily tables:

    data/synthetic/ga_sessions_20161101.parquet
    data/synthetic/ga_sessions_20161102.parquet
    ...

Each row is a session. `hits` is a list of structs, and each hit has a list of
`product` structs, exactly like the source.

On purpose, the data contains the "modelling traps" from guide section 5.6, so
our models and tests have something real to catch:

* sessions that cross midnight appear under two dates with the same visitId
* money is in micros (multiplied by 1,000,000)
* product impressions (isImpression = true) that are not views or sales
* NULLs and placeholders such as "not available in demo dataset" and "(not set)"
* `date` is text ('20161101') in the property time zone (America/Los_Angeles),
  while visitStartTime is epoch seconds in UTC
* a few sessions with totals.visits = NULL (not counted as sessions)

The output is deterministic: the same date and seed always give the same rows,
so regenerating a day never changes it.

Usage
-----
    python -m ingestion.synthetic.generate_ga_sessions                # Nov 2016 to Feb 2017
    python -m ingestion.synthetic.generate_ga_sessions --start 2016-11-01 --end 2016-11-07
"""

from __future__ import annotations

import argparse
import hashlib
import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as pq

PROPERTY_TZ = ZoneInfo("America/Los_Angeles")
MICROS = 1_000_000
NA_DEMO = "not available in demo dataset"
NOT_SET = "(not set)"

# Default window: 4 consecutive months, as guide v3 section 4 suggests.
DEFAULT_START = date(2016, 11, 1)
DEFAULT_END = date(2017, 2, 28)

# --------------------------------------------------------------------------
# Arrow schema: mirrors the BigQuery columns selected in the guide's query.
# BigQuery INT64 -> int64, STRING -> string, BOOL -> bool, RECORD -> struct,
# REPEATED RECORD -> list<struct>. All fields are nullable, as in BigQuery.
# --------------------------------------------------------------------------
TOTALS = pa.struct(
    [
        ("visits", pa.int64()),
        ("hits", pa.int64()),
        ("pageviews", pa.int64()),
        ("timeOnSite", pa.int64()),
        ("bounces", pa.int64()),
        ("transactions", pa.int64()),
        ("transactionRevenue", pa.int64()),
        ("newVisits", pa.int64()),
        ("totalTransactionRevenue", pa.int64()),
        ("sessionQualityDim", pa.int64()),
    ]
)
TRAFFIC_SOURCE = pa.struct(
    [
        ("referralPath", pa.string()),
        ("campaign", pa.string()),
        ("source", pa.string()),
        ("medium", pa.string()),
        ("keyword", pa.string()),
        ("adContent", pa.string()),
        ("isTrueDirect", pa.bool_()),
    ]
)
DEVICE = pa.struct(
    [
        ("browser", pa.string()),
        ("browserVersion", pa.string()),
        ("operatingSystem", pa.string()),
        ("isMobile", pa.bool_()),
        ("deviceCategory", pa.string()),
    ]
)
GEO = pa.struct(
    [
        ("continent", pa.string()),
        ("subContinent", pa.string()),
        ("country", pa.string()),
        ("region", pa.string()),
        ("metro", pa.string()),
        ("city", pa.string()),
        ("networkDomain", pa.string()),
    ]
)
PAGE = pa.struct(
    [
        ("pagePath", pa.string()),
        ("hostname", pa.string()),
        ("pageTitle", pa.string()),
        ("pagePathLevel1", pa.string()),
    ]
)
TRANSACTION = pa.struct(
    [
        ("transactionId", pa.string()),
        ("transactionRevenue", pa.int64()),
        ("transactionTax", pa.int64()),
        ("transactionShipping", pa.int64()),
        ("affiliation", pa.string()),
        ("currencyCode", pa.string()),
    ]
)
ECOMMERCE_ACTION = pa.struct([("action_type", pa.string()), ("step", pa.int64()), ("option", pa.string())])
PRODUCT = pa.struct(
    [
        ("productSKU", pa.string()),
        ("v2ProductName", pa.string()),
        ("v2ProductCategory", pa.string()),
        ("productVariant", pa.string()),
        ("productBrand", pa.string()),
        ("productRevenue", pa.int64()),
        ("productPrice", pa.int64()),
        ("productQuantity", pa.int64()),
        ("productListName", pa.string()),
        ("productListPosition", pa.int64()),
        ("isImpression", pa.bool_()),
        ("isClick", pa.bool_()),
    ]
)
HIT = pa.struct(
    [
        ("hitNumber", pa.int64()),
        ("time", pa.int64()),
        ("hour", pa.int64()),
        ("minute", pa.int64()),
        ("isInteraction", pa.bool_()),
        ("isEntrance", pa.bool_()),
        ("isExit", pa.bool_()),
        ("type", pa.string()),
        ("page", PAGE),
        ("transaction", TRANSACTION),
        ("eCommerceAction", ECOMMERCE_ACTION),
        ("product", pa.list_(PRODUCT)),
    ]
)
SCHEMA = pa.schema(
    [
        ("fullVisitorId", pa.string()),
        ("visitId", pa.int64()),
        ("visitNumber", pa.int64()),
        ("visitStartTime", pa.int64()),
        ("date", pa.string()),
        ("channelGrouping", pa.string()),
        ("totals", TOTALS),
        ("trafficSource", TRAFFIC_SOURCE),
        ("device", DEVICE),
        ("geoNetwork", GEO),
        ("hits", pa.list_(HIT)),
    ]
)

# --------------------------------------------------------------------------
# Small reference lists, loosely shaped like the Google Merchandise Store.
# --------------------------------------------------------------------------
# channel -> (weight, source, medium, campaign, keyword)
CHANNELS = {
    "Organic Search": (40, "google", "organic", NOT_SET, "(not provided)"),
    "Direct": (16, "(direct)", "(none)", NOT_SET, None),
    "Referral": (12, "mall.googleplex.com", "referral", NOT_SET, None),
    "Social": (17, "youtube.com", "referral", NOT_SET, None),
    "Paid Search": (5, "google", "cpc", "AW - Accessories", "+google +merchandise"),
    "Affiliates": (3, "Partners", "affiliate", "Data Share Promo", None),
    "Display": (2, "dfa", "cpm", "1000557 | GA | US | en | Hybrid | GDN | Remarketing", None),
    "(Other)": (1, "bing", "cpc", NOT_SET, None),
}
# (weight, deviceCategory, browser, operatingSystem, isMobile)
DEVICES = [
    (45, "desktop", "Chrome", "Windows", False),
    (18, "desktop", "Chrome", "Macintosh", False),
    (6, "desktop", "Safari", "Macintosh", False),
    (4, "desktop", "Firefox", "Windows", False),
    (2, "desktop", "Internet Explorer", "Windows", False),
    (1, "desktop", "Chrome", "Linux", False),
    (1, "desktop", "Chrome", "Chrome OS", False),
    (9, "mobile", "Safari", "iOS", True),
    (9, "mobile", "Chrome", "Android", True),
    (1, "mobile", "Samsung Internet", "Android", True),
    (3, "tablet", "Safari", "iOS", True),
    (1, "tablet", "Chrome", "Android", True),
]
# (weight, continent, subContinent, country, region, metro, city)
GEOS = [
    (
        25,
        "Americas",
        "Northern America",
        "United States",
        "California",
        "San Francisco-Oakland-San Jose CA",
        "Mountain View",
    ),
    (8, "Americas", "Northern America", "United States", "New York", "New York NY", "New York"),
    (6, "Americas", "Northern America", "United States", NA_DEMO, NA_DEMO, NA_DEMO),
    (4, "Americas", "Northern America", "Canada", "Ontario", NOT_SET, "Toronto"),
    (6, "Asia", "Southern Asia", "India", "Karnataka", NOT_SET, "Bengaluru"),
    (3, "Asia", "Southern Asia", "Nepal", NA_DEMO, NA_DEMO, NA_DEMO),
    (4, "Asia", "Eastern Asia", "Japan", "Tokyo", NOT_SET, "Minato"),
    (5, "Europe", "Northern Europe", "United Kingdom", "England", "London", "London"),
    (4, "Europe", "Western Europe", "Germany", NA_DEMO, NA_DEMO, NA_DEMO),
    (2, "Oceania", "Australasia", "Australia", "New South Wales", NOT_SET, "Sydney"),
    (1, "Africa", "Western Africa", "Nigeria", NA_DEMO, NA_DEMO, NA_DEMO),
    (1, NOT_SET, NOT_SET, NOT_SET, NA_DEMO, NA_DEMO, NA_DEMO),
]
# (sku, name, category, price in USD)
PRODUCTS = [
    (
        "GGOEGAAX0104",
        "Google Men's 100% Cotton Short Sleeve Hero Tee White",
        "Home/Apparel/Men's/Men's-T-Shirts/",
        16.99,
    ),
    (
        "GGOEGAAX0105",
        "Google Men's 100% Cotton Short Sleeve Hero Tee Black",
        "Home/Apparel/Men's/Men's-T-Shirts/",
        16.99,
    ),
    (
        "GGOEYAAJ0332",
        "YouTube Women's Short Sleeve Tri-blend Badge Tee",
        "Home/Apparel/Women's/Women's-T-Shirts/",
        18.99,
    ),
    ("GGOEGHGH0912", "Google Zip Hoodie F/C", "Home/Apparel/Men's/Men's-Outerwear/", 44.79),
    ("GGOEGBRJ037399", "Google Rucksack", "Home/Bags/Backpacks/", 69.99),
    ("GGOEGBMJ013399", "Sport Bag", "Home/Bags/", 4.99),
    ("GGOEGDHC018299", "Google 22 oz Water Bottle", "Home/Drinkware/Water Bottles and Tumblers/", 2.99),
    ("GGOEGDHQ015399", "26 oz Double Wall Insulated Bottle", "Home/Drinkware/", 24.99),
    ("GGOEGOAQ012899", "Ballpoint LED Light Pen", "Home/Office/Writing Instruments/", 2.50),
    ("GGOEGOCB017499", "Leatherette Journal", "Home/Office/", 8.99),
    ("GGOENEBJ079499", "Nest Learning Thermostat 3rd Gen-USA - Stainless Steel", "Nest-USA", 249.00),
    ("GGOENEBQ078999", "Nest Cam Outdoor Security Camera - USA", "Nest-USA", 199.00),
    ("GGOEGAAX0568", "Google Men's Pullover Hoodie Grey", "${productitem.product.origCatName}", 39.99),
    ("GGOEYHPB072210", "YouTube Twill Cap", "Home/Accessories/Hats/", 10.99),
    ("GGOEGEVA022399", "Google Laptop and Cell Phone Stickers", "Home/Accessories/Stickers/", 1.99),
    ("GGOEGFKQ020399", "Google Kick Ball", "Home/Accessories/Fun/", 1.59),
]
LANDING_PAGES = [
    ("/home", "Home"),
    (
        "/google+redesign/apparel/men++s/men++s+t+shirts",
        "Men's T-Shirts | Apparel | Google Merchandise Store",
    ),
    ("/google+redesign/bags", "Bags | Google Merchandise Store"),
    ("/google+redesign/drinkware", "Drinkware | Google Merchandise Store"),
    ("/google+redesign/nest/nest-usa", "Nest-USA | Google Merchandise Store"),
    ("/signin.html", "The Google Merchandise Store - Log In"),
]
HOSTNAME = "shop.googlemerchandisestore.com"

# eCommerceAction.action_type codes (string in the source, see dim_ecommerce_action)
ACT_NONE, ACT_DETAIL, ACT_ADD, ACT_CHECKOUT, ACT_PURCHASE = "0", "2", "3", "5", "6"


def _weighted(rng: random.Random, options: list[tuple] | dict) -> tuple:
    """Pick one option; the first number of each option is its weight."""
    if isinstance(options, dict):
        items = list(options.items())
        weights = [value[0] for _, value in items]
    else:
        items = options
        weights = [option[0] for option in items]
    return rng.choices(items, weights=weights, k=1)[0]


def _rng_for(day: date, seed: int) -> random.Random:
    """A random generator that depends only on (seed, day): reruns are identical."""
    digest = hashlib.sha256(f"{seed}:{day.isoformat()}".encode()).hexdigest()
    return random.Random(int(digest[:16], 16))


def _visitor_id(rng: random.Random, pool: int = 4000) -> str:
    """Pick a visitor from a fixed pool, so the same people come back on other days.

    fullVisitorId is a long digit string in the source; keep it a STRING
    (as a number it would lose precision or leading zeros).
    """
    n = rng.randrange(pool)
    digits = int(hashlib.sha256(f"visitor:{n}".encode()).hexdigest()[:15], 16)
    return str(digits % 9 * 10**18 + digits % 10**18).rjust(19, "0")


@dataclass
class _Session:
    row: dict
    crosses_midnight: bool


def _page(path: str, title: str) -> dict:
    level1 = "/" + path.strip("/").split("/")[0] + "/" if path.strip("/") else "/"
    return {"pagePath": path, "hostname": HOSTNAME, "pageTitle": title, "pagePathLevel1": level1}


def _order_category(menu_path: str) -> str:
    """The category as the source writes it on checkout and purchase rows.

    Pages have a menu path ("Home/Drinkware/Mugs and Cups/"), orders one clean
    name ("Drinkware"). Nest products have none, and "${...}" stays unfilled.
    """
    if menu_path.startswith("Home/"):
        return menu_path.split("/")[1]
    return menu_path if menu_path.startswith("${") else NOT_SET


def _product(
    sku_row: tuple,
    *,
    impression: bool,
    qty: int | None = None,
    revenue: bool = False,
    in_order: bool = False,
    list_name: str | None = None,
    position: int | None = None,
) -> dict:
    sku, name, category, price = sku_row
    price_micros = int(round(price * MICROS))
    return {
        "productSKU": sku,
        "v2ProductName": name,
        "v2ProductCategory": _order_category(category) if in_order else category,
        "productVariant": NOT_SET,
        "productBrand": NOT_SET,
        "productRevenue": price_micros * qty if (revenue and qty) else None,
        "productPrice": price_micros,
        "productQuantity": qty,
        "productListName": list_name or "Category",
        "productListPosition": position,
        "isImpression": True if impression else None,
        "isClick": None,
    }


def _build_session(rng: random.Random, day: date, index: int) -> _Session:
    channel, (_, source, medium, campaign, keyword) = _weighted(rng, CHANNELS)
    _, category, browser, os_name, is_mobile = _weighted(rng, DEVICES)
    _, continent, sub, country, region, metro, city = _weighted(rng, GEOS)

    # Start time in the property time zone. ~2% of sessions start just before
    # midnight so they spill into the next day's table.
    crosses = rng.random() < 0.02
    if crosses:
        local_start = datetime(
            day.year, day.month, day.day, 23, rng.randint(50, 58), rng.randint(0, 59), tzinfo=PROPERTY_TZ
        )
    else:
        local_start = datetime(day.year, day.month, day.day, tzinfo=PROPERTY_TZ) + timedelta(
            seconds=rng.randint(0, 23 * 3600 + 40 * 60)
        )
    visit_start = int(local_start.timestamp())  # epoch seconds, UTC

    visitor = _visitor_id(rng)
    visit_number = rng.choices([1, 2, 3, 4, 8], weights=[70, 15, 8, 5, 2])[0]

    # ---- simulate the hits of the session (a simple shopping funnel) ----
    hits: list[dict] = []
    t_ms = 0

    def add_hit(
        page: dict,
        action: str = ACT_NONE,
        products: list | None = None,
        transaction: dict | None = None,
        hit_type: str = "PAGE",
    ) -> None:
        nonlocal t_ms
        at = local_start + timedelta(milliseconds=t_ms)
        hits.append(
            {
                "hitNumber": len(hits) + 1,
                "time": t_ms,
                "hour": at.hour,
                "minute": at.minute,
                "isInteraction": True,
                "isEntrance": True if not hits else None,
                "isExit": None,
                "type": hit_type,
                "page": page,
                "transaction": transaction
                or {
                    "transactionId": None,
                    "transactionRevenue": None,
                    "transactionTax": None,
                    "transactionShipping": None,
                    "affiliation": None,
                    "currencyCode": "USD",
                },
                "eCommerceAction": {"action_type": action, "step": 1, "option": None},
                "product": products or [],
            }
        )
        t_ms += rng.randint(5_000, 90_000)
        if crosses:  # make sure a midnight session really runs past 00:00
            t_ms += 60_000

    landing_path, landing_title = rng.choice(LANDING_PAGES)
    # Landing page shows a product list: these are IMPRESSIONS, not views.
    shown = rng.sample(PRODUCTS, k=4)
    add_hit(
        _page(landing_path, landing_title),
        products=[_product(p, impression=True, position=i + 1) for i, p in enumerate(shown)],
    )

    bounced = rng.random() < 0.45
    purchased = False
    order_value = 0
    if not bounced:
        for _ in range(rng.randint(0, 3)):
            path, title = rng.choice(LANDING_PAGES)
            add_hit(_page(path, title))
        if rng.random() < 0.35:  # product detail view
            viewed = rng.choice(shown)
            add_hit(
                _page(f"/google+redesign/{viewed[0].lower()}", viewed[1]),
                ACT_DETAIL,
                [_product(viewed, impression=False)],
            )
            if rng.random() < 0.35:  # add to cart
                qty = rng.choice([1, 1, 1, 2, 3])
                add_hit(
                    _page("/basket.html", "Shopping Cart"),
                    ACT_ADD,
                    [_product(viewed, impression=False, qty=qty)],
                    hit_type="EVENT",
                )
                if rng.random() < 0.55:  # checkout
                    add_hit(
                        _page("/yourinfo.html", "Checkout Your Information"),
                        ACT_CHECKOUT,
                        [_product(viewed, impression=False, qty=qty, in_order=True)],
                    )
                    if rng.random() < 0.6:  # purchase
                        purchased = True
                        item = int(round(viewed[3] * MICROS)) * qty
                        tax = int(item * 0.08)
                        shipping = 6 * MICROS if item < 50 * MICROS else 0
                        order_value = item + tax + shipping
                        add_hit(
                            _page("/ordercompleted.html", "Checkout Confirmation"),
                            ACT_PURCHASE,
                            [_product(viewed, impression=False, qty=qty, revenue=True, in_order=True)],
                            transaction={
                                "transactionId": f"ORD{day:%Y%m%d}{index:05d}",
                                "transactionRevenue": order_value,
                                "transactionTax": tax,
                                "transactionShipping": shipping,
                                "affiliation": "Google Merchandise Store",
                                "currencyCode": "USD",
                            },
                        )
    hits[-1]["isExit"] = True

    pageviews = sum(1 for h in hits if h["type"] == "PAGE")
    time_on_site = None if len(hits) == 1 else hits[-1]["time"] // 1000
    totals = {
        # ~1% of rows are non-interactive "sessions" where visits is NULL.
        "visits": None if rng.random() < 0.01 else 1,
        "hits": len(hits),
        "pageviews": pageviews,
        "timeOnSite": time_on_site,
        "bounces": 1 if len(hits) == 1 else None,
        "transactions": 1 if purchased else None,
        "transactionRevenue": order_value if purchased else None,
        "newVisits": 1 if visit_number == 1 else None,
        "totalTransactionRevenue": order_value if purchased else None,
        "sessionQualityDim": rng.randint(1, 100) if rng.random() < 0.5 else None,
    }
    row = {
        "fullVisitorId": visitor,
        "visitId": visit_start,  # in GA, visitId is usually the start time
        "visitNumber": visit_number,
        "visitStartTime": visit_start,
        "date": f"{day:%Y%m%d}",  # TEXT in the source; bronze converts it to DATE
        "channelGrouping": channel,
        "totals": totals,
        "trafficSource": {
            "referralPath": "/" if medium == "referral" else None,
            "campaign": campaign,
            "source": source,
            "medium": medium,
            "keyword": keyword,
            "adContent": None,
            "isTrueDirect": True if channel == "Direct" else None,
        },
        "device": {
            "browser": browser,
            "browserVersion": NA_DEMO,
            "operatingSystem": os_name,
            "isMobile": is_mobile,
            "deviceCategory": category,
        },
        "geoNetwork": {
            "continent": continent,
            "subContinent": sub,
            "country": country,
            "region": region,
            "metro": metro,
            "city": city,
            "networkDomain": rng.choice(["(not set)", "unknown.unknown", "comcast.net", NA_DEMO]),
        },
        "hits": hits,
    }
    return _Session(row=row, crosses_midnight=crosses)


def _midnight_offset_ms(session: dict, next_day: date) -> int:
    start = datetime.fromtimestamp(session["visitStartTime"], PROPERTY_TZ)
    midnight = datetime(next_day.year, next_day.month, next_day.day, tzinfo=PROPERTY_TZ)
    return int((midnight - start).total_seconds() * 1000)


def _part_of_session(session: dict, hits: list[dict], on_day: date, first_part: bool) -> dict:
    """One date's share of a session that crosses midnight.

    GA reports such a session as two rows: same fullVisitorId and visitId, but
    different `date`, each with only its own hits and totals. That is why
    visitId alone is not a unique key. Revenue stays with the row whose hits
    contain the purchase, so the two rows never double count.
    """
    hits = [dict(h) for h in hits]
    for i, h in enumerate(hits, start=1):
        h["hitNumber"] = i
        h["isEntrance"] = True if i == 1 else None
    purchase = next((h for h in hits if h["eCommerceAction"]["action_type"] == ACT_PURCHASE), None)
    revenue = purchase["transaction"]["transactionRevenue"] if purchase else None
    row = dict(session)
    row["date"] = f"{on_day:%Y%m%d}"
    row["hits"] = hits
    row["totals"] = {
        **session["totals"],
        "hits": len(hits),
        "pageviews": sum(1 for h in hits if h["type"] == "PAGE"),
        "newVisits": session["totals"]["newVisits"] if first_part else None,
        "bounces": None,
        "transactions": 1 if purchase else None,
        "transactionRevenue": revenue,
        "totalTransactionRevenue": revenue,
    }
    return row


def _split_at_midnight(session: dict, day: date) -> tuple[dict, dict]:
    """Split a session that started on `day` into (part on day, part on day + 1)."""
    next_day = day + timedelta(days=1)
    cut = _midnight_offset_ms(session, next_day)
    before = [h for h in session["hits"] if h["time"] < cut]
    after = [h for h in session["hits"] if h["time"] >= cut]
    if not after:  # keep at least one hit after midnight
        before, after = before[:-1] or before, before[-1:]
    return (_part_of_session(session, before, day, True), _part_of_session(session, after, next_day, False))


def generate_day(day: date, sessions_per_day: int = 40, seed: int = 42) -> list[dict]:
    """All session rows for one `date`, including spill-over from the day before."""
    rows = []
    for s in _sessions_started_on(day, sessions_per_day, seed):
        rows.append(_split_at_midnight(s.row, day)[0] if s.crosses_midnight else s.row)
    # Sessions from the previous day that ran past midnight also appear today.
    for s in _sessions_started_on(day - timedelta(days=1), sessions_per_day, seed):
        if s.crosses_midnight:
            rows.append(_split_at_midnight(s.row, day - timedelta(days=1))[1])
    return rows


def _sessions_started_on(day: date, sessions_per_day: int, seed: int) -> list[_Session]:
    rng = _rng_for(day, seed)
    count = max(1, int(rng.gauss(sessions_per_day, sessions_per_day * 0.15)))
    return [_build_session(rng, day, i) for i in range(count)]


def day_table(day: date, sessions_per_day: int = 40, seed: int = 42) -> pa.Table:
    return pa.Table.from_pylist(generate_day(day, sessions_per_day, seed), schema=SCHEMA)


def write_range(
    start: date, end: date, out_dir: Path, sessions_per_day: int = 40, seed: int = 42
) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    day = start
    while day <= end:
        path = out_dir / f"ga_sessions_{day:%Y%m%d}.parquet"
        pq.write_table(day_table(day, sessions_per_day, seed), path)
        written.append(path)
        day += timedelta(days=1)
    return written


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--start", type=date.fromisoformat, default=DEFAULT_START)
    parser.add_argument("--end", type=date.fromisoformat, default=DEFAULT_END)
    parser.add_argument("--sessions-per-day", type=int, default=40)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", type=Path, default=Path("data/synthetic"))
    args = parser.parse_args(argv)
    if args.end < args.start:
        parser.error("--end must be on or after --start")
    files = write_range(args.start, args.end, args.out, args.sessions_per_day, args.seed)
    rows = sum(pq.read_metadata(f).num_rows for f in files)
    print(f"wrote {len(files)} daily files, {rows} sessions, to {args.out}/")


if __name__ == "__main__":
    main()
