"""Generate a small, synthetic Olist-shaped dataset for CI.

The real Olist CSVs are CC BY-NC-SA 4.0 and are not committed, so CI loads this fixture
instead: the same 9 files, the same headers and value formats (so `load_olist.py` infers the
same column types), and consistent keys between tables. Every value is made up.

    uv run python scripts/make_ci_fixture.py            # -> tests/fixtures/olist_sample/

The output is deterministic (fixed seed). Tests that need the full dataset (exact counts,
the eval gold SQL) are marked `realdata` and skipped in CI.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import random
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "olist_sample"

N_CUSTOMERS = 80
N_ORDERS = 100
N_PRODUCTS = 30
N_SELLERS = 12

FIRST_PURCHASE = dt.datetime(2016, 10, 4, 9, 0, 0)
# Same latest order date as the real data, so the default REFERENCE_DATE is 2018-10-17.
LAST_PURCHASE = dt.datetime(2018, 10, 17, 17, 30, 54)

PLACES = [  # (state, city, zip prefix, lat, lng): a handful of real Brazilian cities
    ("SP", "sao paulo", "01310", -23.561414, -46.655881),
    ("SP", "campinas", "13010", -22.905560, -47.060830),
    ("RJ", "rio de janeiro", "20040", -22.906847, -43.172897),
    ("MG", "belo horizonte", "30130", -19.916681, -43.934493),
    ("RS", "porto alegre", "90010", -30.034647, -51.217658),
    ("PR", "curitiba", "80010", -25.428954, -49.267137),
    ("BA", "salvador", "40010", -12.971111, -38.510833),
    ("SC", "florianopolis", "88010", -27.596910, -48.549580),
]
CATEGORIES = [
    ("cama_mesa_banho", "bed_bath_table"),
    ("beleza_saude", "health_beauty"),
    ("esporte_lazer", "sports_leisure"),
    ("informatica_acessorios", "computers_accessories"),
    ("moveis_decoracao", "furniture_decor"),
    ("utilidades_domesticas", "housewares"),
    ("relogios_presentes", "watches_gifts"),
    ("telefonia", "telephony"),
]
STATUSES = ["delivered"] * 14 + ["shipped", "canceled", "invoiced", "processing", "unavailable"]
PAYMENT_TYPES = ["credit_card"] * 6 + ["boleto"] * 2 + ["voucher", "debit_card"]
COMMENTS = ["", "", "", "Produto chegou bem.", "Entrega atrasou.", "Recomendo.", "Nao recebi."]


def ts(value: dt.datetime | None) -> str:
    return "" if value is None else value.strftime("%Y-%m-%d %H:%M:%S")


def money(value: float) -> str:
    return f"{value:.2f}"


def make(rng: random.Random) -> dict[str, tuple[list[str], list[list[str]]]]:
    def hex_id() -> str:
        return f"{rng.getrandbits(128):032x}"

    def zip_code(prefix: str) -> str:
        return prefix[:3] + f"{rng.randrange(100):02d}"

    def place() -> tuple[str, str, str, float, float]:
        return rng.choice(PLACES)

    # customers / sellers / geolocation
    customers, geolocation, zips = [], [], set()
    unique_ids = [hex_id() for _ in range(N_CUSTOMERS - 8)]  # some people order twice
    for i in range(N_CUSTOMERS):
        state, city, prefix, _, _ = place()
        z = zip_code(prefix)
        zips.add((z, state, city, prefix))
        unique = unique_ids[i] if i < len(unique_ids) else rng.choice(unique_ids)
        customers.append([hex_id(), unique, z, city, state])
    sellers = []
    for _ in range(N_SELLERS):
        state, city, prefix, _, _ = place()
        z = zip_code(prefix)
        zips.add((z, state, city, prefix))
        sellers.append([hex_id(), z, city, state])
    coords = {p[2]: (p[3], p[4]) for p in PLACES}
    for z, state, city, prefix in sorted(zips):
        lat, lng = coords[prefix]
        for _ in range(2):
            geolocation.append(
                [
                    z,
                    f"{lat + rng.uniform(-0.01, 0.01):.14f}",
                    f"{lng + rng.uniform(-0.01, 0.01):.14f}",
                    city,
                    state,
                ]
            )

    # products
    products = []
    for i in range(N_PRODUCTS):
        category = "" if i == N_PRODUCTS - 1 else rng.choice(CATEGORIES)[0]  # one uncategorised
        weight = 40425 if i == 0 else rng.randrange(100, 15000)  # real max needs INTEGER
        products.append(
            [
                hex_id(),
                category,
                "" if category == "" else str(rng.randrange(20, 70)),
                "" if category == "" else str(rng.randrange(100, 3000)),
                "" if category == "" else str(rng.randrange(1, 6)),
                str(weight),
                str(rng.randrange(10, 80)),
                str(rng.randrange(2, 60)),
                str(rng.randrange(10, 60)),
            ]
        )

    # orders, items, payments, reviews
    span = (LAST_PURCHASE - FIRST_PURCHASE).total_seconds()
    orders, items, payments, reviews = [], [], [], []
    for i in range(N_ORDERS):
        purchase = (
            LAST_PURCHASE if i == 0 else FIRST_PURCHASE + dt.timedelta(seconds=rng.uniform(0, span))
        ).replace(microsecond=0)
        status = "canceled" if i == 0 else rng.choice(STATUSES)
        approved = purchase + dt.timedelta(minutes=rng.randrange(10, 2000))
        estimated = (purchase + dt.timedelta(days=rng.randrange(15, 40))).replace(
            hour=0, minute=0, second=0
        )
        carrier = delivered = None
        if status in ("delivered", "shipped"):
            carrier = approved + dt.timedelta(days=rng.randrange(1, 6), hours=rng.randrange(24))
        if status == "delivered":
            # about a third arrive after the estimate, some by more than a week
            late = rng.random() < 0.35
            delivered = (
                estimated + dt.timedelta(days=rng.randrange(1, 20), hours=rng.randrange(24))
                if late
                else carrier + dt.timedelta(days=rng.randrange(2, 12), hours=rng.randrange(24))
            )
            delivered = min(delivered, LAST_PURCHASE)
        order_id = hex_id()
        orders.append(
            [
                order_id,
                customers[i % N_CUSTOMERS][0],
                status,
                ts(purchase),
                "" if status == "canceled" and rng.random() < 0.5 else ts(approved),
                ts(carrier),
                ts(delivered),
                ts(estimated),
            ]
        )
        if status == "unavailable":
            continue  # like the real data: no items for unavailable orders
        total = 0.0
        for n in range(1, rng.choice([1, 1, 1, 2, 3]) + 1):
            price = round(rng.uniform(9.9, 600), 2)
            freight = round(rng.uniform(5, 60), 2)
            total += price + freight
            items.append(
                [
                    order_id,
                    str(n),
                    rng.choice(products)[0],
                    rng.choice(sellers)[0],
                    ts(approved + dt.timedelta(days=6)),
                    money(price),
                    money(freight),
                ]
            )
        installments = rng.choice([1, 1, 2, 3, 6, 10])
        if rng.random() < 0.1:  # voucher + card split
            voucher = round(total * 0.3, 2)
            payments.append([order_id, "1", "voucher", "1", money(voucher)])
            payments.append(
                [order_id, "2", "credit_card", str(installments), money(total - voucher)]
            )
        else:
            payments.append(
                [order_id, "1", rng.choice(PAYMENT_TYPES), str(installments), money(total)]
            )
        if delivered is not None or rng.random() < 0.3:
            created = (delivered or estimated).replace(hour=0, minute=0, second=0)
            comment = rng.choice(COMMENTS)
            reviews.append(
                [
                    hex_id(),
                    order_id,
                    str(rng.choice([1, 2, 3, 4, 5, 5, 5])),
                    "" if not comment else rng.choice(["", "Bom", "Ruim"]),
                    comment,
                    ts(created + dt.timedelta(days=1)),
                    ts(created + dt.timedelta(days=2, hours=rng.randrange(24))),
                ]
            )

    return {
        "olist_customers_dataset.csv": (
            [
                "customer_id",
                "customer_unique_id",
                "customer_zip_code_prefix",
                "customer_city",
                "customer_state",
            ],
            customers,
        ),
        "olist_geolocation_dataset.csv": (
            [
                "geolocation_zip_code_prefix",
                "geolocation_lat",
                "geolocation_lng",
                "geolocation_city",
                "geolocation_state",
            ],
            geolocation,
        ),
        "olist_order_items_dataset.csv": (
            [
                "order_id",
                "order_item_id",
                "product_id",
                "seller_id",
                "shipping_limit_date",
                "price",
                "freight_value",
            ],
            items,
        ),
        "olist_order_payments_dataset.csv": (
            [
                "order_id",
                "payment_sequential",
                "payment_type",
                "payment_installments",
                "payment_value",
            ],
            payments,
        ),
        "olist_order_reviews_dataset.csv": (
            [
                "review_id",
                "order_id",
                "review_score",
                "review_comment_title",
                "review_comment_message",
                "review_creation_date",
                "review_answer_timestamp",
            ],
            reviews,
        ),
        "olist_orders_dataset.csv": (
            [
                "order_id",
                "customer_id",
                "order_status",
                "order_purchase_timestamp",
                "order_approved_at",
                "order_delivered_carrier_date",
                "order_delivered_customer_date",
                "order_estimated_delivery_date",
            ],
            orders,
        ),
        "olist_products_dataset.csv": (
            [
                "product_id",
                "product_category_name",
                "product_name_lenght",
                "product_description_lenght",
                "product_photos_qty",
                "product_weight_g",
                "product_length_cm",
                "product_height_cm",
                "product_width_cm",
            ],
            products,
        ),
        "olist_sellers_dataset.csv": (
            ["seller_id", "seller_zip_code_prefix", "seller_city", "seller_state"],
            sellers,
        ),
        "product_category_name_translation.csv": (
            ["product_category_name", "product_category_name_english"],
            [list(c) for c in CATEGORIES],
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=OUT_DIR)
    parser.add_argument("--seed", type=int, default=20261213)
    args = parser.parse_args(argv)

    args.out.mkdir(parents=True, exist_ok=True)
    for name, (header, rows) in make(random.Random(args.seed)).items():  # noqa: S311 - not crypto
        # QUOTE_MINIMAL leaves empty fields unquoted, which COPY loads as NULL (like the real files)
        with (args.out / name).open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
            writer.writerow(header)
            writer.writerows(rows)
        print(f"{name}: {len(rows)} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
