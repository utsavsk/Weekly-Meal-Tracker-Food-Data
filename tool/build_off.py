"""Builds assets/foods/off_india.sqlite: Open Food Facts products sold in India.

Open Food Facts (https://world.openfoodfacts.org) is under the Open Database
License (ODbL 1.0); its individual values are under the Database Contents
License. The file this script writes is a derivative database, so it's
published under the ODbL together with this script, in the public repo
utsavsk/Weekly-Meal-Tracker-Food-Data, and the app credits Open Food Facts on
every product from it. Keep it a separate file: don't merge it into the USDA
databases.

Usage (the export is about 1.6 GB, updated daily):

    curl -LO https://static.openfoodfacts.org/data/en.openfoodfacts.org.products.csv.gz
    python3 -I tool/food_db/build_off.py en.openfoodfacts.org.products.csv.gz assets/foods/off_india.sqlite

Keeps products whose countries include India and that have a barcode, a name, energy and the three macros, with energy close to what the macros give.
Nutrients are per 100 g, or per 100 ml when the serving is in ml. The layout
matches branded.sqlite (tool/food_db/build_branded.py), with the barcode as
the id.

Open Food Facts is typed in by volunteers, so values that can't be right are
left out rather than passed on (see micro_g, serving, clean_name). The online
lookup in lib/data/foods/open_food_facts.dart applies the same checks; keep
the two in step.
"""

import csv
import gzip
import os
import re
import sqlite3
import sys
from collections import Counter
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_branded import MICROS, tidy  # noqa: E402
from names import TOKENIZE  # noqa: E402

SCHEMA_VERSION = 2
COUNTRY = "en:india"

# Open Food Facts column -> (branded.sqlite column, factor to the units there).
# It gives everything in grams per 100 g; branded.sqlite keeps sugars and fats
# in grams and the rest in milligrams or micrograms, as micros.dart does.
OFF_MICROS = {
    "sugars_100g": ("sugar", 1),
    "added-sugars_100g": ("added_sugar", 1),
    "saturated-fat_100g": ("sat_fat", 1),
    "trans-fat_100g": ("trans_fat", 1),
    "cholesterol_100g": ("cholesterol", 1000),
    "sodium_100g": ("sodium", 1000),
    "potassium_100g": ("potassium", 1000),
    "calcium_100g": ("calcium", 1000),
    "iron_100g": ("iron", 1000),
    "vitamin-c_100g": ("vitamin_c", 1000),
    "vitamin-d_100g": ("vitamin_d", 1e6),
}
SCALES = dict(MICROS.values())

# Sodium in table salt, g per 100 g: nothing has more.
SALT_SODIUM = 39.34

# The most of each (g per 100 g) a food can plausibly hold: about what the
# richest real ones have (cocoa and salt substitutes for potassium, dried
# herbs for iron, egg yolk powder for cholesterol).
CEILINGS = {"cholesterol": 3, "potassium": 10, "calcium": 2, "iron": 0.1, "vitamin_c": 2, "vitamin_d": 250e-6}

csv.field_size_limit(100_000_000)


def num(s):
    try:
        x = float(s)
    except (TypeError, ValueError):
        return None
    return x if x == x else None  # NaN


def sodium_g(x, macros):
    """Sodium in g per 100 g, or None when the value can't be right.

    Indian packs print sodium in mg, and many contributors type that number
    into the grams field: a biscuit with "281 g" of sodium per 100 g. More
    than pure salt holds can only be that mistake, so it's read as mg. Less
    than that but more salt than the macros leave room for (oats at 9.5 g)
    is wrong too, but could be mg or a slipped decimal point, so it's dropped.
    A plain 0 is nearly always "not filled in" (table salt has it), so it's
    unknown too.
    """
    if x is None or x <= 0:
        return None
    if x > SALT_SODIUM:
        x /= 1000
        if x > SALT_SODIUM:
            return None
    # 2.5 g of salt per g of sodium; 5 g of slack for rounding on the label.
    if x * 2.5 > 100 - macros + 5:
        return None
    return x


def micro_g(col, x, prot, carbs, fat):
    """A label nutrient in g per 100 g, or None when it can't be right.

    The same mistake as sodium's turns up in every nutrient that packs print
    in mg. More than the food has room for beside its macros can only be mg
    ("236 g" of calcium in chocolate milk is 236 mg); above the ceiling but
    possible by weight could be anything, so it's dropped. Vitamin D is
    printed in µg or IU, so a value over its ceiling is dropped either way.
    Sugars can't exceed carbohydrate, nor saturated or trans fat the fat.
    """
    if x is None or x < 0:
        return None
    if col == "sodium":
        return sodium_g(x, prot + carbs + fat)
    if col in ("sugar", "added_sugar"):
        return x if x <= carbs + 0.5 else None
    if col in ("sat_fat", "trans_fat"):
        return x if x <= fat + 0.5 else None
    ceiling = CEILINGS[col]
    if x > ceiling:
        if col == "vitamin_d" or x <= 100 - (prot + carbs + fat) + 5:
            return None
        x /= 1000
        if x > ceiling:
            return None
    if col == "cholesterol" and x > fat + 0.05:  # it's part of the fat
        return None
    return x


def energy_ok(kcal, prot, carbs, fat, fiber, alcohol):
    """Whether the energy is what the macros give, near enough. Fibre may or
    may not be counted in the carbohydrate, and alcohol isn't a macro."""
    expected = 4 * prot + 4 * carbs + 9 * fat
    slack = max(30, 0.2 * max(kcal, expected)) + 4 * (fiber or 0)
    return expected - slack <= kcal <= expected + slack + 7 * (alcohol or 0)


def test_barcode(digits: str) -> bool:
    """A pattern someone typed to try the form: 12345678, 0000000000000."""
    body = digits.lstrip("0")
    return len(set(body)) < 3 or body in "1234567890123456789" or body in "98765432109876543210"


_SIZE = r"\d+(?:[.,]\d+)?\s*(?:g|gm|gms|grm|grms|gram|grams|kg|ml|l|ltr|litre|liter)\b\.?"
_TRAILING_SIZE = re.compile(r"(?:[\s,\-–(\[]|\bpack of\b|\bpc\b|\bx\b)*" + _SIZE + r"(?:\s*(?:pc|pack|pouch|jar|bottle|tin))?[\s)\]]*$", re.I)
# Latin and the Indian scripts (Devanagari to Malayalam).
_LETTER = re.compile(r"[A-Za-zÀ-ɏऀ-ൿ]")


_PLACEHOLDERS = {"test", "foo", "food", "product", "unknown", "none", "name"}

# A product named just its brand says nothing when the brand makes many things
# ("Parle" by Parle, among 110 Parle products), so it's left out of search and
# still found by its barcode. For a brand that is one product ("Sprite") the
# name is the right one.
BIG_BRAND = 20


def clean_name(name: str, brand: str):
    """The product's name without the brand repeated after it ("Happy happy
    biscuit - Parle - Parle") or a pack size ("Parle-G 250g", "Maggi (800g)"),
    or None when what's left doesn't name anything ("H", "8901595972111") or
    is in a script the app's users won't search in."""
    name = tidy(name)
    while True:
        cut = _TRAILING_SIZE.sub("", name).strip()
        parts = re.split(r"\s+[-–|]\s+", cut)
        while len(parts) > 1 and brand and parts[-1].strip().lower() == brand.lower():
            parts.pop()
        cut = re.sub(r"^(?:[-–|,]\s+)+|(?:\s+[-–|,])+$", "", " - ".join(parts).strip())
        if cut == name:
            break
        name = cut
    # "7up" and "50-50" are names; "H", "Test" and a barcode typed as the name aren't.
    letters, digits = len(_LETTER.findall(name)), sum(c.isdigit() for c in name)
    if letters + digits < 3 or (letters == 0 and digits >= 6) or name.lower() in _PLACEHOLDERS:
        return None
    if name.islower():  # "maggi" -> "Maggi"
        name = name[0].upper() + name[1:]
    return name


def fmt(size: float) -> str:
    return f"{round(size, 1):g}"


_UNIT_WORDS = {"serving", "servings", "serve", "serves", "portion", "portions", "g", "gm", "gms", "gram", "grams", "ml", "per"}


def serving(text: str, size, per_ml: bool):
    """(label, size) for the pack's serving, or (None, None) when it isn't a
    real portion: 100 g or ml is the basis the values are given on ("1 serving
    (100 g)" on a tin of ghee), and outside 2 g to 500 g (1 litre for drinks)
    is a typing mistake or the whole pack. The serving is what the + button
    logs, so a wrong one matters more than a missing one.

    Labels come out one way: "2 biscuits (15 g)" when the pack names a count,
    otherwise "1 serving (15 g)".
    """
    if size is None or not 2 <= size <= (1000 if per_ml else 500):
        return None, None
    size = round(size, 1)
    amount = f"{fmt(size)} {'ml' if per_ml else 'g'}"
    # What the text says besides the weight: "2 biscuits", "1 Pack", "".
    words = re.sub(r"\(.*?\)|" + _SIZE, " ", text or "", flags=re.I)
    words = re.sub(r"\s+", " ", words).strip(" ,:;-=/").lower()
    m = re.fullmatch(r"(\d+(?:[./]\d+)?)\s+([a-z]+(?: [a-z]+)?)", words)
    named = m is not None and not set(m.group(2).split()) & _UNIT_WORDS
    if size == 100 and not named:
        return None, None
    return (f"{m.group(1)} {m.group(2)} ({amount})" if named else f"1 serving ({amount})"), size


def build(src: str, out: str) -> None:
    products = {}
    seen = kept_rows = 0
    with gzip.open(src, "rt", encoding="utf-8", newline="") as f:
        rows = csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
        for r in rows:
            seen += 1
            if COUNTRY not in (r.get("countries_tags") or "").split(","):
                continue
            digits = re.sub(r"\D", "", r.get("code") or "")
            if len(digits) not in (8, 12, 13, 14) or test_barcode(digits):
                continue
            brand = tidy((r.get("brands") or "").split(",")[0])
            name = clean_name(r.get("product_name") or "", brand)
            if not name:
                continue
            kj = num(r.get("energy-kj_100g")) or num(r.get("energy_100g"))
            kcal = num(r.get("energy-kcal_100g"))
            if kcal is None and kj is not None:
                kcal = kj / 4.184
            prot, carbs, fat = (num(r.get(k)) for k in ("proteins_100g", "carbohydrates_100g", "fat_100g"))
            if (
                kcal is None
                or None in (prot, carbs, fat)
                or not 0 <= kcal <= 900
                or min(prot, carbs, fat) < 0
                or prot + carbs + fat > 101
            ):
                continue
            fiber = num(r.get("fiber_100g"))
            if fiber is not None and (fiber < 0 or fiber + prot + fat > 105):
                fiber = None
            if not energy_ok(kcal, prot, carbs, fat, fiber, num(r.get("alcohol_100g"))):
                continue
            # 0 is nearly always "not filled in", unless there's no
            # carbohydrate for the fibre to be part of.
            if fiber == 0 and carbs > 0:
                fiber = None
            gtin = int(digits)
            modified = int(num(r.get("last_modified_t")) or 0)
            if gtin in products and products[gtin]["modified"] >= modified:
                continue
            # The export has no unit column: a serving written in ml ("200 ml")
            # means a drink, whose values are per 100 ml.
            text = r.get("serving_size") or ""
            unit = (r.get("serving_quantity_unit") or "").strip().lower() or (
                "ml" if re.search(r"\d\s*ml\b", text, re.I) and not re.search(r"\d\s*g\b", text, re.I) else "g")
            per_ml = unit == "ml"
            label, size = serving(text, num(r.get("serving_quantity")), per_ml) if unit in ("g", "ml") else (None, None)
            micros = {}
            for key, (col, factor) in OFF_MICROS.items():
                x = micro_g(col, num(r.get(key)), prot, carbs, fat)
                if x is not None:
                    micros[col] = x * factor
            products[gtin] = dict(
                modified=modified, name=name, brand=brand,
                category=tidy((r.get("main_category_en") or "").strip()),
                per_ml=per_ml, kcal=kcal, prot=prot, carbs=carbs, fat=fat,
                fiber=fiber, size=size, label=label, micros=micros,
            )
            kept_rows += 1
    print(f"{seen} products read, {kept_rows} rows for India, {len(products)} barcodes")

    if os.path.exists(out):
        os.remove(out)
    db = sqlite3.connect(out)
    micro_cols = [c for c, _ in MICROS.values()]
    db.executescript(
        """
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE brands (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
        -- Same layout as branded.sqlite; id is the barcode.
        CREATE TABLE products (
          id INTEGER PRIMARY KEY,
          gtin INTEGER NOT NULL,
          name TEXT NOT NULL,
          brand INTEGER NOT NULL,
          category INTEGER NOT NULL,
          per_ml INTEGER NOT NULL,
          kcal INTEGER NOT NULL,
          protein_d INTEGER NOT NULL,
          carbs_d INTEGER NOT NULL,
          fat_d INTEGER NOT NULL,
          fiber_d INTEGER,
          serving_label TEXT,
          serving_size REAL,
          """ + ",\n          ".join(f"{c} INTEGER" for c in micro_cols) + """
        );
        CREATE INDEX products_gtin ON products(gtin);
        CREATE VIRTUAL TABLE products_fts USING fts5(
          name, brand, content='', tokenize=""" + f'"{TOKENIZE}"' + """
        );
        """
    )
    ids = {"brands": {}, "categories": {}}

    def lookup(table, name):
        t = ids[table]
        if name not in t:
            t[name] = len(t) + 1
            db.execute(f"INSERT INTO {table} VALUES (?,?)", (t[name], name))
        return t[name]

    brand_sizes = Counter(p["brand"] for p in products.values())
    unsearchable = 0
    for gtin, p in sorted(products.items()):
        micros = [None if p["micros"].get(c) is None else round(p["micros"][c] * SCALES[c]) for c in micro_cols]
        db.execute(
            f"INSERT INTO products VALUES ({','.join('?' * (13 + len(micro_cols)))})",
            (
                gtin, gtin, p["name"], lookup("brands", p["brand"]), lookup("categories", p["category"]),
                int(p["per_ml"]), round(p["kcal"]), round(p["prot"] * 10), round(p["carbs"] * 10),
                round(p["fat"] * 10), None if p["fiber"] is None else round(p["fiber"] * 10),
                p["label"], p["size"], *micros,
            ),
        )
        if p["name"].lower() == p["brand"].lower() and brand_sizes[p["brand"]] >= BIG_BRAND:
            unsearchable += 1
            continue
        db.execute("INSERT INTO products_fts(rowid, name, brand) VALUES (?,?,?)", (gtin, p["name"], p["brand"]))
    db.executemany(
        "INSERT INTO meta VALUES (?,?)",
        [
            ("schema_version", str(SCHEMA_VERSION)),
            ("source", "Open Food Facts (openfoodfacts.org), products sold in India; "
                       "Open Database License (ODbL 1.0), contents under the Database Contents License"),
            ("built", date.today().isoformat()),
            ("product_count", str(len(products))),
        ],
    )
    db.execute("INSERT INTO products_fts(products_fts) VALUES ('optimize')")
    db.commit()
    db.execute("VACUUM")
    db.close()
    print(f"{out}: {len(products)} products ({unsearchable} found by barcode only), "
          f"{os.path.getsize(out) / 1e6:.1f} MB")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    build(sys.argv[1], sys.argv[2])
