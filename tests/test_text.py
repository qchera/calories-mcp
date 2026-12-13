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
        ("012345678905", "0012345678905"),  # UPC-A: OFF's 13-digit form with a leading 0.
        ("0 12345 67890 5", "0012345678905"),
        ("0-12345-67890-5", "0012345678905"),
        ("0012345678905", "0012345678905"),
        ("96385074", "96385074"),  # EAN-8 as is.
        ("12345678901231", "12345678901231"),  # 14 digits (GTIN-14) as is.
        ("abcdefghijkl", "abcdefghijkl"),  # 12 characters, not digits: not padded.
        ("١٢٣٤٥٦٧٨٩٠١٢", "١٢٣٤٥٦٧٨٩٠١٢"),  # Non-ASCII digits: not padded.
        (" - ", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_barcode_drops_spaces_and_hyphens(barcode, expected):
    assert normalize_barcode(barcode) == expected
