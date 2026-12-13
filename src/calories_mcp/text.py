"""Text keys for lookups: what a food alias, a recipe name or a barcode is matched by."""

import re
import unicodedata

from calories_mcp.errors import CaloriesError

# Whitespace and hyphens: how a barcode is printed on a pack ("4 820237 692566").
BARCODE_SEPARATORS = re.compile(r"[\s-]+")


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
    """A barcode without whitespace and hyphens ("4 820237-692566" -> "4820237692566"), or
    None for missing or blank. `foods.barcode` holds this function's output, so a lookup
    and the UNIQUE check match however the code was typed."""
    if barcode is None:
        return None
    return BARCODE_SEPARATORS.sub("", barcode) or None
