"""Readable names, default portions and a "common" flag for the bundled USDA foods.

USDA names read like a database ("Chicken, broilers or fryers, breast, meat only,
cooked, fried"). This turns them into short names people would type ("Chicken
breast, fried"), picks a sensible default portion ("1 medium", not "1 unit
(yield from 1 lb raw meat)"), and marks everyday foods so search puts them first.

Rules cover every food; tool/food_db/common.csv overrides the name and portion for
the foods people log most, and only foods listed there count as common.

build.py runs this as its last step. To update the committed database without the
USDA download (the original names and portions are all in it):

    python3 -I tool/food_db/names.py assets/foods/usda.sqlite tool/food_db/common.csv
"""

import csv
import re
import sqlite3
import sys
import unicodedata

SCHEMA_VERSION = 6

# Parts of a USDA name that tell people nothing.
_DROP = [
    r"broilers or fryers", r"broiler", r"meat only", r"flesh only", r"flesh",
    r"all commercial varieties", r"commercial", r"commercially prepared",
    r"regular", r"prepared", r"NFS", r"enriched", r"unenriched", r"fluid",
    r"all grades", r"choice", r"select", r"separable lean and fat", r"separable lean only",
    r"trimmed to \d+/\d+\"? fat", r"trimmed to \d+\"? fat", r"year round average",
    r"mature seeds", r"fresh", r"composite of trimmed retail cuts", r"retail cuts",
    r"includes .*", r".*USDA.*", r"without salt", r"without added salt",
    r"ready-to-eat", r"total can contents", r"drained solids", r"solids and liquids",
    r"imported", r"domestic",
]
_DROP_RE = re.compile(r"^(?:" + "|".join(_DROP) + r")$", re.I)

# Body parts and cuts that read naturally after the food: "Chicken breast".
_PARTS = {
    "breast", "thigh", "wing", "wings", "drumstick", "leg", "back", "ground",
    "liver", "heart", "tenderloin", "loin", "chop", "chops", "ribs", "brisket",
    "sirloin", "steak", "fillet", "fillets", "whole", "white", "yolk", "skin",
}

# Plural heads people type in the singular.
_SINGULAR = {
    "Apples": "Apple", "Bananas": "Banana", "Oranges": "Orange", "Peaches": "Peach",
    "Pears": "Pear", "Plums": "Plum", "Grapes": "Grapes", "Potatoes": "Potato",
    "Tomatoes": "Tomato", "Onions": "Onion", "Carrots": "Carrot", "Peppers": "Pepper",
    "Mushrooms": "Mushroom", "Eggs": "Egg", "Nuts": "Nuts", "Cereals": "Cereal",
    "Cookies": "Cookie", "Crackers": "Cracker", "Muffins": "Muffin", "Rolls": "Roll",
    "Bagels": "Bagel", "Waffles": "Waffle", "Pancakes": "Pancake", "Tortillas": "Tortilla",
    "Apricots": "Apricot", "Cherries": "Cherries", "Strawberries": "Strawberries",
    "Blueberries": "Blueberries", "Raspberries": "Raspberries", "Lemons": "Lemon",
    "Limes": "Lime", "Avocados": "Avocado", "Cucumbers": "Cucumber", "Beans": "Beans",
    "Lentils": "Lentils", "Peas": "Peas", "Snacks": "Snack", "Candies": "Candy",
    "Pies": "Pie", "Cakes": "Cake", "Puddings": "Pudding", "Sauces": "Sauce", "Soups": "Soup",
}

# Ways of cooking; a specific one makes a plain "cooked" redundant.
_METHODS = {
    "boiled", "fried", "roasted", "baked", "grilled", "broiled", "steamed", "stewed",
    "braised", "pan-fried", "pan-browned", "microwaved", "scrambled", "poached", "smoked",
}


def _simplify(part: str) -> str:
    part = re.sub(r"(\d+)% lean meat / \d+% fat", r"\1% lean", part)
    part = re.sub(r"\s*\(.*?\)", "", part)
    return part.strip(" .")


def short_name(name: str) -> str:
    """'Chicken, broilers or fryers, breast, meat only, cooked, fried' -> 'Chicken breast, fried'."""
    parts = [_simplify(p) for p in name.split(",")]
    parts = [p for p in parts if p and not _DROP_RE.match(p)]
    if not parts:
        return name
    head = _SINGULAR.get(parts[0], parts[0])
    rest = parts[1:]
    if rest and rest[0].lower() in _PARTS:
        head = f"{head} {rest[0].lower()}" if rest[0].lower() != "ground" else f"Ground {head.lower()}"
        rest = rest[1:]
    if any(p.lower() in _METHODS for p in rest):
        rest = [p for p in rest if p.lower() != "cooked"]
    # Keep it short: the descriptors that matter most come last in USDA names
    # (how it's cooked), so keep the first two and the last.
    if len(rest) > 3:
        rest = rest[:2] + rest[-1:]
    out = ", ".join([head, *rest])
    return out[:1].upper() + out[1:]


def long_name(name: str) -> str:
    """Fallback when two foods share a short name: the USDA name with only the
    noise removed, so the details that tell them apart stay."""
    parts = [_simplify(p) for p in name.split(",")]
    keep = [p for p in parts if p and not re.match(r"^(?:includes .*|.*USDA.*|year round average)$", p, re.I)]
    head = _SINGULAR.get(keep[0], keep[0]) if keep else name
    return ", ".join([head, *keep[1:]])


def base_name(short: str) -> str:
    """What variants of a food share: 'Chicken breast, fried' -> 'Chicken breast'."""
    return short.split(",")[0].strip()


_BAD_PORTION = re.compile(r"yield|\blb\b|pkg|package|recipe|batch|container|can\b|cubic|bunch|head\b|loaf|jar|bottle", re.I)
_GOOD_PORTION = [
    (re.compile(r"\bmedium\b", re.I), 30),
    (re.compile(r"\b(breast|thigh|wing|drumstick|fillet|chop|patty|link|egg|large)\b", re.I), 28),
    (re.compile(r"\bslice\b", re.I), 26),
    (re.compile(r"\b(piece|each|item|fruit|bar|cookie|muffin|roll|tortilla|bagel)\b", re.I), 22),
    (re.compile(r"\bcup\b", re.I), 20),
    (re.compile(r"serving", re.I), 16),
    (re.compile(r"\b(tbsp|tablespoon)\b", re.I), 12),
    (re.compile(r"\b(small)\b", re.I), 8),
    (re.compile(r"\boz\b", re.I), 4),
]


def portion_score(label: str, grams: float) -> int:
    """Higher is a better default portion; 0 or less means use 100 g."""
    if _BAD_PORTION.search(label) or grams < 3 or grams > 600:
        return -100
    score = max((s for r, s in _GOOD_PORTION if r.search(label)), default=1)
    if re.match(r"^1\b", label):
        score += 5
    return score


def default_portion(portions):
    """portions: [(seq, label, grams)] -> the seq to use by default, or None for 100 g."""
    best = max(portions, key=lambda p: (portion_score(p[1], p[2]), -p[0]), default=None)
    if best is None or portion_score(best[1], best[2]) <= 0:
        return None
    return best[0]


def read_common(path):
    """common.csv: name (exact USDA name), short (optional), portion (optional: text in the portion's label, or "100 g")."""
    with open(path, newline="", encoding="utf-8") as f:
        return {r["name"].strip(): r for r in csv.DictReader(f) if r["name"].strip() and not r["name"].startswith("#")}


def apply(db_path: str, common_path: str) -> None:
    common = read_common(common_path)
    db = sqlite3.connect(db_path)
    cols = {r[1] for r in db.execute("PRAGMA table_info(foods)")}
    for col, decl in [("short_name", "TEXT"), ("base", "TEXT"), ("common", "INTEGER NOT NULL DEFAULT 0"), ("default_seq", "INTEGER")]:
        if col not in cols:
            db.execute(f"ALTER TABLE foods ADD COLUMN {col} {decl}")

    # USDA notes that mean nothing to people: "1 avocado, NS as to Florida or California".
    db.execute("UPDATE portions SET label = rtrim(substr(label, 1, instr(label, ', NS as to') - 1)) WHERE instr(label, ', NS as to') > 0")

    portions = {}
    for fdc_id, seq, label, grams in db.execute("SELECT fdc_id, seq, label, grams FROM portions"):
        portions.setdefault(fdc_id, []).append((seq, label, grams))

    # Indian dishes (indian.py, source 3) are named by hand.
    foods = db.execute("SELECT fdc_id, name FROM foods WHERE source != 3").fetchall()
    taken = {}
    for _, name in foods:
        taken[short_name(name)] = taken.get(short_name(name), 0) + 1
    common_shorts = {c["short"].strip() for c in common.values() if c.get("short", "").strip()}
    long_taken = {}
    for _, name in foods:
        if taken[short_name(name)] > 1:
            long_taken[long_name(name)] = long_taken.get(long_name(name), 0) + 1

    found = set()
    rows = []
    for fdc_id, name in foods:
        c = common.get(name)
        short = c and c.get("short", "").strip()
        if not short:
            short = short_name(name)
            # Shared with another food, or with a common food's name: keep the
            # details, and if even that is shared, the source's own name (whose
            # brackets often tell foods apart: "Cheeseburger (McDonalds)").
            if taken[short] > 1 or short in common_shorts:
                short = long_name(name)
                if long_taken.get(short, 0) > 1 or short in common_shorts:
                    short = name
        seq = default_portion(portions.get(fdc_id, []))
        if c and c.get("portion", "").strip():
            want = c["portion"].strip().lower()
            if want == "100 g":
                seq = None
            else:
                match = [p for p in portions.get(fdc_id, []) if want in p[1].lower()]
                if not match:
                    sys.exit(f"common.csv: no portion with '{want}' for '{name}'")
                seq = match[0][0]
        if c:
            found.add(name)
        rows.append((short, base_name(short_name(name)) if short == name else base_name(short), 1 if c else 0, seq, fdc_id))
    missing = set(common) - found
    if missing:
        sys.exit("common.csv names not in the database:\n  " + "\n  ".join(sorted(missing)))
    db.executemany("UPDATE foods SET short_name = ?, base = ?, common = ?, default_seq = ? WHERE fdc_id = ?", rows)
    db.execute("CREATE INDEX IF NOT EXISTS foods_base ON foods(base)")

    build_fts(db)
    db.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    db.execute("INSERT OR REPLACE INTO meta VALUES ('common_count', ?)", (str(len(found)),))
    db.commit()
    db.execute("VACUUM")
    db.close()
    print(f"{db_path}: short names for {len(rows)} foods, {len(found)} common")


# FTS5's unicode61 tokenizer breaks words at combining marks, so "दाल" became
# "द" + "ल" and matched inside "विंदालू" (vindaloo). The vowel signs and other
# marks of the Indian scripts (Devanagari to Malayalam) are kept as parts of
# words instead.
INDIC_MARKS = "".join(
    chr(c) for c in range(0x0900, 0x0D80) if unicodedata.category(chr(c)) in ("Mn", "Mc")
)
TOKENIZE = f"porter unicode61 remove_diacritics 2 tokenchars '{INDIC_MARKS}'"


def build_fts(db):
    """Search the short name first, then other names (indian.txt), the full USDA
    name and the category."""
    db.execute("CREATE TABLE IF NOT EXISTS aliases (fdc_id INTEGER NOT NULL, alias TEXT NOT NULL)")
    db.execute("DROP TABLE IF EXISTS foods_fts")
    db.execute(
        "CREATE VIRTUAL TABLE foods_fts USING fts5(short_name, aliases, name, category, content='', "
        f'tokenize="{TOKENIZE}")'
    )
    db.execute(
        "INSERT INTO foods_fts(rowid, short_name, aliases, name, category) "
        "SELECT f.fdc_id, f.short_name, (SELECT group_concat(alias, ' ; ') FROM aliases a WHERE a.fdc_id = f.fdc_id), "
        "f.name, f.category FROM foods f"
    )
    db.execute("INSERT INTO foods_fts(foods_fts) VALUES ('optimize')")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    apply(sys.argv[1], sys.argv[2])
