"""Text keys for lookups: what a food alias or a recipe name is matched by."""

import unicodedata

from calories_mcp.errors import CaloriesError


def normalize_key(text: str) -> str:
    """The lookup key of a name: trimmed, inner whitespace collapsed, NFC, casefolded.

    Python does the folding because SQLite's lower() and NOCASE fold ASCII only, not Cyrillic.
    `food_aliases.alias` and `recipes.name_key` hold this function's output.
    """
    key = unicodedata.normalize("NFC", " ".join(text.split())).casefold()
    if not key:
        raise CaloriesError("A name can't be empty")
    return key
