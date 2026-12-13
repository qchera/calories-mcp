-- Rewrite foods.barcode to the canonical form of text.normalize_barcode(): no whitespace or
-- hyphens, and a 12-digit UPC-A padded with a leading 0 to the 13-digit EAN form that Open
-- Food Facts returns. Rows saved before that rule may hold "4 820237 692566" or a 12-digit
-- UPC-A, which a lookup by the typed code would miss.
--
-- Whitespace covered: space, tab, LF, CR, no-break space (what a barcode could be typed with).
-- If two rows collapse to one barcode, UNIQUE fails and migrate() rolls this migration back:
-- the owner merges the two foods by hand, then the server starts again.

UPDATE foods
SET barcode = NULLIF(
    replace(replace(replace(replace(replace(replace(
        barcode, ' ', ''), char(9), ''), char(10), ''), char(13), ''), char(160), ''), '-', ''),
    '')
WHERE barcode IS NOT NULL;

UPDATE foods
SET barcode = '0' || barcode
WHERE barcode GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]';
