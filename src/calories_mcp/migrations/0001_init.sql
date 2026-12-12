-- 0001: food library, recipes and the diary.
-- Nutrients are per 100 g; NULL means unknown, never 0 by default.
-- Timestamps are ISO 8601 UTC text ("2026-12-13T08:30:00Z").

CREATE TABLE foods (
    id         INTEGER PRIMARY KEY,
    name       TEXT    NOT NULL CHECK (trim(name) <> ''),
    brand      TEXT,
    barcode    TEXT    UNIQUE,
    kcal       REAL    CHECK (kcal IS NULL OR kcal >= 0),
    protein    REAL    CHECK (protein IS NULL OR protein >= 0),
    fat        REAL    CHECK (fat IS NULL OR fat >= 0),
    carbs      REAL    CHECK (carbs IS NULL OR carbs >= 0),
    serving_g  REAL    CHECK (serving_g IS NULL OR serving_g > 0),
    source     TEXT    NOT NULL CHECK (source IN ('off', 'usda', 'label', 'estimate')),
    source_ref TEXT,
    verified   INTEGER NOT NULL DEFAULT 0 CHECK (verified IN (0, 1)),
    created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
) STRICT;

-- What the owner calls a food ("гранола", "йогурт"). The app stores aliases lowercased with
-- Python's str.lower(): SQLite's lower() and NOCASE fold ASCII only, not Cyrillic.
CREATE TABLE food_aliases (
    food_id INTEGER NOT NULL REFERENCES foods (id) ON DELETE CASCADE,
    alias   TEXT    NOT NULL CHECK (trim(alias) <> ''),
    PRIMARY KEY (food_id, alias)
) STRICT;

CREATE INDEX food_aliases_alias ON food_aliases (alias);

-- A dish made of library foods. At least one of portions / cooked_weight_g is known, so an
-- entry can be logged as "½ portion" or "300 g of the cooked dish".
CREATE TABLE recipes (
    id              INTEGER PRIMARY KEY,
    name            TEXT    NOT NULL UNIQUE CHECK (trim(name) <> ''),
    portions        REAL    CHECK (portions IS NULL OR portions > 0),
    cooked_weight_g REAL    CHECK (cooked_weight_g IS NULL OR cooked_weight_g > 0),
    created_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK (portions IS NOT NULL OR cooked_weight_g IS NOT NULL)
) STRICT;

CREATE TABLE recipe_items (
    id        INTEGER PRIMARY KEY,
    recipe_id INTEGER NOT NULL REFERENCES recipes (id) ON DELETE CASCADE,
    food_id   INTEGER NOT NULL REFERENCES foods (id) ON DELETE RESTRICT,
    grams     REAL    NOT NULL CHECK (grams > 0)
) STRICT;

CREATE INDEX recipe_items_recipe_id ON recipe_items (recipe_id);
CREATE INDEX recipe_items_food_id ON recipe_items (food_id);

-- What was eaten. kcal / protein / fat / carbs are a snapshot of the eaten amount (not per
-- 100 g) taken when the entry is written, so editing a food later doesn't change history.
CREATE TABLE entries (
    id            INTEGER PRIMARY KEY,
    eaten_on      TEXT    NOT NULL
                  CHECK (eaten_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    eaten_at      TEXT    NOT NULL,
    food_id       INTEGER REFERENCES foods (id) ON DELETE RESTRICT,
    recipe_id     INTEGER REFERENCES recipes (id) ON DELETE RESTRICT,
    grams         REAL,
    portions      REAL,
    name_snapshot TEXT    NOT NULL,
    kcal          REAL,
    protein       REAL,
    fat           REAL,
    carbs         REAL,
    created_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK ((food_id IS NULL) <> (recipe_id IS NULL)),
    CHECK ((grams IS NOT NULL AND grams > 0 AND portions IS NULL)
        OR (portions IS NOT NULL AND portions > 0 AND grams IS NULL))
) STRICT;

CREATE INDEX entries_eaten_on ON entries (eaten_on);
CREATE INDEX entries_food_id ON entries (food_id);
CREATE INDEX entries_recipe_id ON entries (recipe_id);
