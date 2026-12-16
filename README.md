# Weekly Meal Tracker food data: Open Food Facts, India

`off_india.sqlite` holds the packaged food products sold in India from
[Open Food Facts](https://world.openfoodfacts.org), as bundled in the Weekly
Meal Tracker iPhone app so they can be found by name or barcode with no
internet connection.

- **Products:** 10501 (built 2026-12-16 from Open Food Facts' daily export)
- **What was kept:** products whose countries include India, with a name,
  energy, protein, carbohydrate and fat, where the energy is close to what the
  macros give. When a barcode appears twice, the most recently edited one is
  kept.
- **Changes from the source:** values per 100 g (or 100 ml for drinks) stored
  as whole numbers (grams × 10, minerals in mg, vitamin D in µg × 10);
  all-capital names put in title case; first brand only; brands and
  categories moved to lookup tables; a full-text index on name and brand.
- **Values left out:** Open Food Facts is typed in by volunteers, so values
  that can't be right are corrected or left out rather than passed on. Sodium
  above what pure salt holds is read as milligrams typed into the grams
  field; sodium and other minerals and vitamins above a ceiling are dropped;
  a "serving" that is really the per-100 basis, or far too small or large, is
  dropped; pack sizes and repeated brand names are taken off product names;
  test barcodes and placeholder names are skipped. The rules are in
  `tool/build_off.py`.

## Licence

This database is made available under the Open Database License:
https://opendatacommons.org/licenses/odbl/1-0/. Any rights in individual
contents of the database are licensed under the Database Contents License:
https://opendatacommons.org/licenses/dbcl/1-0/.

It is a derivative of the Open Food Facts database
(https://world.openfoodfacts.org), © Open Food Facts contributors, also under
the ODbL.

## Rebuilding it

```bash
curl -LO https://static.openfoodfacts.org/data/en.openfoodfacts.org.products.csv.gz
python3 -I tool/build_off.py en.openfoodfacts.org.products.csv.gz off_india.sqlite
```

The scripts in `tool/` are the ones the app uses (`build_off.py` borrows
the name tidying and nutrient list from `build_branded.py`, and the search
index settings from `names.py`).

## Contributing

To add or correct a product, edit it on Open Food Facts; it will be in the
next build. Questions about the app:
https://utsavsk.github.io/Weekly-Meal-Tracker-Support-Website/support/
