"""Builds assets/foods/branded.sqlite from the USDA FoodData Central Branded Foods CSV.

Branded Foods is public domain (CC0): packaged US products with barcodes. Usage:

    curl -LO https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_branded_food_csv_2026-04-30.zip
    unzip FoodData_Central_branded_food_csv_2026-04-30.zip -d branded
    python3 -I tool/food_db/build_branded.py branded/<folder> assets/foods/branded.sqlite

Keeps one row per barcode (the latest), drops discontinued products and ones
with missing or implausible nutrition. Nutrients are per 100 g, or per 100 ml
when the serving is in ml. Bump SCHEMA_VERSION when the layout changes (the
app checks it).
"""

import csv
import os
import re
import sqlite3
import sys
from datetime import date

SCHEMA_VERSION = 2

NUTRIENTS = {"1008": "kcal", "1003": "protein_g", "1005": "carbs_g", "1004": "fat_g", "1079": "fiber_g"}
# Label nutrients kept, as FDC id -> (column, scale). Columns match the keys in
# lib/domain/micros.dart and hold round(amount per 100 g/ml * scale).
MICROS = {
    "2000": ("sugar", 10),
    "1235": ("added_sugar", 10),
    "1258": ("sat_fat", 10),
    "1257": ("trans_fat", 10),
    "1253": ("cholesterol", 1),
    "1093": ("sodium", 1),
    "1092": ("potassium", 1),
    "1087": ("calcium", 1),
    "1089": ("iron", 10),
    "1162": ("vitamin_c", 1),
    "1114": ("vitamin_d", 10),
}
VITAMIN_D_IU = "1110"  # converted to µg (40 IU = 1 µg) when 1114 is missing

# Some products only give energy as Atwater factors.
ENERGY_FALLBACK = ("2047", "2048")

ML_UNITS = {"ml", "mlt"}
G_UNITS = {"g", "grm", "gm"}

csv.field_size_limit(10_000_000)

_SMALL = {"a", "an", "and", "as", "at", "by", "de", "for", "in", "of", "on", "or", "the", "to", "with", "w/"}
_KEEP_UPPER = {"bbq", "usa", "us", "uk", "xl", "xxl", "ii", "iii", "iv", "pb", "dha", "mct", "b12", "100%"}


def tidy(s: str) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip())
    letters = [c for c in s if c.isalpha()]
    # Title-case names that are all or mostly capitals ("SWANSON BROTH BEEF").
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.7:
        words = []
        for i, w in enumerate(s.lower().split(" ")):
            if w in _KEEP_UPPER:
                words.append(w.upper())
            elif i > 0 and w in _SMALL:
                words.append(w)
            else:
                words.append(re.sub(r"(^|[-/(&])([a-z])", lambda m: m.group(1) + m.group(2).upper(), w))
        s = " ".join(words)
        s = re.sub(r"'S\b", "'s", s)
    return s


def num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def read(path):
    with open(path, newline="", encoding="utf-8") as f:
        yield from csv.DictReader(f)


def serving_label(household: str, size: float, unit: str) -> str:
    unit_word = "ml" if unit in ML_UNITS else "g"
    amount = f"{size:g} {unit_word}"
    household = re.sub(r"\s+", " ", (household or "").strip())
    if not household or household.lower() in {"amount per serving", "serving", "1 serving", "none", "onz"}:
        return f"1 serving ({amount})"
    household = re.sub(r"\b(oza|fl oza)\b", "fl oz", household, flags=re.I)
    household = re.sub(r"\bonz\b", "oz", household, flags=re.I)
    if re.search(r"\d\s*(g|ml|grm|mlt)\b", household, re.I):
        return household.lower() if household.isupper() else household
    label = household.lower() if household.isupper() else household
    return f"{label} ({amount})"


def build(src: str, out: str) -> None:
    products = {}  # gtin -> row dict (latest available_date wins)
    for r in read(os.path.join(src, "branded_food.csv")):
        if r.get("discontinued_date"):
            continue
        digits = re.sub(r"\D", "", r["gtin_upc"] or "")
        if len(digits) not in (8, 12, 13, 14):
            continue
        gtin = int(digits)
        prev = products.get(gtin)
        if prev and prev["available"] >= (r["available_date"] or ""):
            continue
        products[gtin] = {
            "fdc_id": int(r["fdc_id"]),
            "available": r["available_date"] or "",
            "brand": tidy(r["brand_name"] or r["brand_owner"]),
            "category": (r["branded_food_category"] or "").strip(),
            "size": num(r["serving_size"]),
            "unit": (r["serving_size_unit"] or "").strip().lower(),
            "household": r["household_serving_fulltext"],
        }
    by_fdc = {p["fdc_id"]: g for g, p in products.items()}
    print(f"{len(products)} barcodes after de-duplication")

    for r in read(os.path.join(src, "food.csv")):
        g = by_fdc.get(int(r["fdc_id"]))
        if g is not None:
            products[g]["name"] = tidy(r["description"])

    for r in read(os.path.join(src, "food_nutrient.csv")):
        nid = r["nutrient_id"]
        if nid not in NUTRIENTS and nid not in ENERGY_FALLBACK and nid not in MICROS and nid != VITAMIN_D_IU:
            continue
        g = by_fdc.get(int(r["fdc_id"]))
        if g is None:
            continue
        a = num(r["amount"])
        if a is None:
            continue
        p = products[g]
        if nid in ENERGY_FALLBACK:
            p.setdefault("kcal_alt", a)
        elif nid in MICROS:
            if a >= 0:
                p.setdefault("micros", {})[MICROS[nid][0]] = a
        elif nid == VITAMIN_D_IU:
            if a >= 0:
                p.setdefault("micros", {}).setdefault("vitamin_d_iu", a)
        else:
            p[NUTRIENTS[nid]] = a

    if os.path.exists(out):
        os.remove(out)
    db = sqlite3.connect(out)
    db.executescript(
        """
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE brands (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
        -- Nutrients are stored as whole numbers to keep the file small:
        -- kcal per 100 g/ml, grams per 100 g/ml times 10.
        CREATE TABLE products (
          id INTEGER PRIMARY KEY,         -- FDC id
          gtin INTEGER NOT NULL,          -- barcode as a number (GTIN-14 without leading zeros)
          name TEXT NOT NULL,
          brand INTEGER NOT NULL,         -- brands.id
          category INTEGER NOT NULL,      -- categories.id
          per_ml INTEGER NOT NULL,        -- 1: nutrients per 100 ml
          kcal INTEGER NOT NULL,
          protein_d INTEGER NOT NULL,
          carbs_d INTEGER NOT NULL,
          fat_d INTEGER NOT NULL,
          fiber_d INTEGER,
          serving_label TEXT,             -- "2 cookies (28 g)"
          serving_size REAL,              -- g or ml in one serving
          """ + ",\n          ".join(f"{c} INTEGER" for c, _ in MICROS.values()) + """
        );
        CREATE INDEX products_gtin ON products(gtin);
        CREATE VIRTUAL TABLE products_fts USING fts5(
          name, brand, content='', tokenize='porter unicode61 remove_diacritics 2'
        );
        """
    )
    brands, categories = {}, {}

    def lookup(table, ids, name):
        if name not in ids:
            ids[name] = len(ids) + 1
            db.execute(f"INSERT INTO {table} VALUES (?,?)", (ids[name], name))
        return ids[name]

    kept = dropped = 0
    for gtin, p in products.items():
        kcal = p.get("kcal", p.get("kcal_alt"))
        prot, carbs, fat = p.get("protein_g"), p.get("carbs_g"), p.get("fat_g")
        name = p.get("name") or ""
        if (
            not name
            or kcal is None
            or None in (prot, carbs, fat)
            or not 0 <= kcal <= 900
            or min(prot, carbs, fat) < 0
            or prot + carbs + fat > 101
            # Energy far from what the macros say: a typo in the source.
            or abs(kcal - (4 * prot + 4 * carbs + 9 * fat)) > max(60, 0.35 * kcal)
        ):
            dropped += 1
            continue
        per_ml = p["unit"] in ML_UNITS
        size = p["size"] if p["size"] and p["size"] > 0 and p["unit"] in ML_UNITS | G_UNITS else None
        label = serving_label(p["household"], size, p["unit"]) if size else None
        fiber = p.get("fiber_g")
        m = p.get("micros", {})
        if "vitamin_d" not in m and "vitamin_d_iu" in m:
            m["vitamin_d"] = m["vitamin_d_iu"] / 40
        micros = [None if m.get(c) is None else round(m[c] * scale) for c, scale in MICROS.values()]
        db.execute(
            f"INSERT INTO products VALUES ({','.join('?' * (13 + len(MICROS)))})",
            (
                p["fdc_id"], gtin, name, lookup("brands", brands, p["brand"]),
                lookup("categories", categories, p["category"]), int(per_ml),
                round(kcal), round(prot * 10), round(carbs * 10), round(fat * 10),
                None if fiber is None or fiber < 0 else round(fiber * 10), label, size, *micros,
            ),
        )
        db.execute("INSERT INTO products_fts(rowid, name, brand) VALUES (?,?,?)", (p["fdc_id"], name, p["brand"]))
        kept += 1
    db.executemany(
        "INSERT INTO meta VALUES (?,?)",
        [
            ("schema_version", str(SCHEMA_VERSION)),
            ("source", f"USDA FoodData Central Branded Foods ({os.path.basename(src.rstrip('/'))}), public domain (CC0)"),
            ("built", date.today().isoformat()),
            ("product_count", str(kept)),
        ],
    )
    db.execute("INSERT INTO products_fts(products_fts) VALUES ('optimize')")
    db.commit()
    db.execute("VACUUM")
    db.close()
    print(f"{out}: {kept} products kept, {dropped} dropped, {os.path.getsize(out) / 1e6:.1f} MB")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    build(sys.argv[1], sys.argv[2])
