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

Keeps products whose countries include India and that have a name, energy and
the three macros, with energy close to what the macros give. Nutrients are per
100 g, or per 100 ml when the serving is in ml. The layout matches
branded.sqlite (tool/food_db/build_branded.py), with the barcode as the id.
"""

import csv
import gzip
import os
import re
import sqlite3
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_branded import MICROS, tidy  # noqa: E402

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

csv.field_size_limit(100_000_000)


def num(s):
    try:
        x = float(s)
    except (TypeError, ValueError):
        return None
    return x if x == x else None  # NaN


def serving_label(text: str, size: float, per_ml: bool) -> str:
    amount = f"{size:g} {'ml' if per_ml else 'g'}"
    text = re.sub(r"\s+", " ", (text or "").strip())
    if not text:
        return f"1 serving ({amount})"
    if re.search(r"\d\s*(g|ml)\b", text, re.I):
        return f"1 serving ({text})" if re.match(r"\d", text) and "(" not in text else text
    return f"{text} ({amount})"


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
            if len(digits) not in (8, 12, 13, 14):
                continue
            name = tidy(r.get("product_name") or "")
            if not name:
                continue
            if name.islower():  # "maggi" -> "Maggi"
                name = name[0].upper() + name[1:]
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
                or abs(kcal - (4 * prot + 4 * carbs + 9 * fat)) > max(60, 0.35 * kcal)
            ):
                continue
            gtin = int(digits)
            modified = int(num(r.get("last_modified_t")) or 0)
            if gtin in products and products[gtin]["modified"] >= modified:
                continue
            # The export has no unit column: a serving written in ml ("200 ml")
            # means a drink, whose values are per 100 ml.
            text = r.get("serving_size") or ""
            unit = (r.get("serving_quantity_unit") or "").strip().lower() or (
                "ml" if re.search(r"\d\s*ml\b", text, re.I) and not re.search(r"\d\s*g\b", text, re.I) else "g")
            size = num(r.get("serving_quantity"))
            per_ml = unit == "ml"
            has_size = size is not None and 0 < size < 5000 and unit in ("", "g", "ml")
            fiber = num(r.get("fiber_100g"))
            micros = {}
            for key, (col, factor) in OFF_MICROS.items():
                x = num(r.get(key))
                if x is not None and x >= 0:
                    micros[col] = x * factor
            brand = tidy((r.get("brands") or "").split(",")[0])
            products[gtin] = dict(
                modified=modified, name=name, brand=brand,
                category=tidy((r.get("main_category_en") or "").strip()),
                per_ml=per_ml, kcal=kcal, prot=prot, carbs=carbs, fat=fat,
                fiber=fiber if fiber is not None and fiber >= 0 else None,
                size=size if has_size else None,
                label=serving_label(r.get("serving_size"), size, per_ml) if has_size else None,
                micros=micros,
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
          name, brand, content='', tokenize='porter unicode61 remove_diacritics 2'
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
    print(f"{out}: {len(products)} products, {os.path.getsize(out) / 1e6:.1f} MB")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    build(sys.argv[1], sys.argv[2])
