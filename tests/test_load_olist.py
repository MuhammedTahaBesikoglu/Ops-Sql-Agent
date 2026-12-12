"""Unit tests for the CSV -> table schema inference in scripts/load_olist.py (no DB needed)."""

from pathlib import Path

import pytest
from scripts.load_olist import (
    classify_value,
    infer_column_types,
    merge_types,
    read_table_spec,
    table_name_for,
)


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("olist_orders_dataset.csv", "orders"),
        ("olist_order_items_dataset.csv", "order_items"),
        ("product_category_name_translation.csv", "product_category_name_translation"),
    ],
)
def test_table_name_for(filename: str, expected: str) -> None:
    assert table_name_for(filename) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", "SMALLINT"),
        ("40000", "INTEGER"),
        ("3000000000", "BIGINT"),
        ("58.90", "NUMERIC"),
        ("-23.54562128115268", "NUMERIC"),
        ("2017-10-02 10:56:33", "TIMESTAMP"),
        ("2018-01-18", "TIMESTAMP"),
        ("01037", "TEXT"),  # leading zero -> must stay text
        ("e481f51cbdc54678b7cc49136f2d6af7", "TEXT"),
        ("sao paulo", "TEXT"),
    ],
)
def test_classify_value(value: str, expected: str) -> None:
    assert classify_value(value) == expected


def test_merge_types_widens_numbers_and_rejects_mixing() -> None:
    assert merge_types(None, "SMALLINT") == "SMALLINT"
    assert merge_types("SMALLINT", "INTEGER") == "INTEGER"
    assert merge_types("INTEGER", "NUMERIC") == "NUMERIC"
    assert merge_types("TIMESTAMP", "SMALLINT") == "TEXT"


def test_infer_column_types() -> None:
    header = ["order_id", "order_item_id", "price", "ts", "seller_zip_code_prefix", "empty"]
    rows = [
        ["abc123", "1", "10.50", "2017-01-01 00:00:00", "13023", ""],
        ["def456", "2", "7", "", "13844", ""],
    ]
    assert infer_column_types(header, rows) == [
        "TEXT",  # hex id
        "SMALLINT",  # ordinal, not a hash id
        "NUMERIC",  # int + decimal widen to NUMERIC
        "TIMESTAMP",  # empty value is NULL, ignored
        "TEXT",  # zip prefix forced to TEXT even without leading zeros
        "TEXT",  # all-NULL column
    ]


def test_read_table_spec_handles_bom_and_multiline(tmp_path: Path) -> None:
    path = tmp_path / "olist_order_reviews_dataset.csv"
    path.write_text(
        '﻿"review_id","review_score","review_comment_message"\n'
        '"r1",5,"linha um\nlinha dois"\n'
        '"r2",3,\n',
        encoding="utf-8",
    )
    spec = read_table_spec(path)
    assert spec.table == "order_reviews"
    assert spec.columns == ("review_id", "review_score", "review_comment_message")
    assert spec.types == ("TEXT", "SMALLINT", "TEXT")


@pytest.mark.integration
def test_skip_if_loaded_does_not_touch_the_data(db_available: None, monkeypatch) -> None:
    """Docker restarts run the loader with --skip-if-loaded: it must not reload."""
    from scripts import load_olist

    assert load_olist.already_loaded() is True

    def fail(_data_dir: Path) -> None:
        raise AssertionError("load() must not run when the data is already there")

    monkeypatch.setattr(load_olist, "load", fail)
    assert load_olist.main(["--skip-if-loaded", "--data-dir", "does-not-exist"]) == 0
