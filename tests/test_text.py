"""Lookup keys: the same name typed differently gives the same key."""

import unicodedata

import pytest

from calories_mcp.errors import CaloriesError
from calories_mcp.text import normalize_barcode, normalize_key


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("  Гранола  AXA ", "гранола axa"),
        ("Борщ", "борщ"),
        ("йогурт\t\nгрецький", "йогурт грецький"),
        (unicodedata.normalize("NFD", "Йогурт"), "йогурт"),  # й as и + combining breve
        ("Straße", "strasse"),
    ],
)
def test_normalize_key(text, expected):
    assert normalize_key(text) == expected


@pytest.mark.parametrize("text", ["", "   ", "\t\n"])
def test_normalize_key_rejects_empty(text):
    with pytest.raises(CaloriesError):
        normalize_key(text)


@pytest.mark.parametrize(
    ("barcode", "expected"),
    [
        ("4 820237 692566", "4820237692566"),
        ("4820237-692566", "4820237692566"),
        ("\t4820237\u00a0692566\n", "4820237692566"),
        ("4820237692566", "4820237692566"),
        (" - ", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_barcode_drops_spaces_and_hyphens(barcode, expected):
    assert normalize_barcode(barcode) == expected
