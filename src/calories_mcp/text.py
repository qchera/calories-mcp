"""Text keys for lookups: what a food alias, a recipe name or a barcode is matched by."""

import re
import unicodedata

from calories_mcp.errors import CaloriesError

# Whitespace and hyphens: how a barcode is printed on a pack ("4 820237 692566").
BARCODE_SEPARATORS = re.compile(r"[\s-]+")
# A UPC-A (US, Canada) has 12 digits; Open Food Facts stores it as EAN-13 with a leading 0.
UPC_A_DIGITS = 12


def normalize_key(text: str) -> str:
    """The lookup key of a name: trimmed, inner whitespace collapsed, NFC, casefolded.

    Python does the folding because SQLite's lower() and NOCASE fold ASCII only, not Cyrillic.
    `food_aliases.alias` and `recipes.name_key` hold this function's output.
    """
    key = unicodedata.normalize("NFC", " ".join(text.split())).casefold()
    if not key:
        raise CaloriesError("A name can't be empty")
    return key


def normalize_barcode(barcode: str | None) -> str | None:
    """The canonical form of a barcode, or None for missing or blank.

    Whitespace and hyphens are dropped ("4 820237-692566" -> "4820237692566"), and a 12-digit
    UPC-A gets a leading 0 ("012345678905" -> "0012345678905"): the 13-digit EAN form Open
    Food Facts returns as `code` for it. EAN-8, EAN-13 and 14-digit codes stay as they are.
    `foods.barcode` holds this function's output (migration 0002 rewrote older rows), and
    `off.product_out` gives it, so a lookup, the UNIQUE check and an OFF product's code match
    however the code was typed.
    """
    if barcode is None:
        return None
    code = BARCODE_SEPARATORS.sub("", barcode)
    if len(code) == UPC_A_DIGITS and code.isascii() and code.isdigit():
        code = "0" + code
    return code or None
