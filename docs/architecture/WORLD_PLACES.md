# Worldwide offline place search

Find Place searches a GeoNames gazetteer, the configured regional places database
and matching saved waypoints. Type a name or alias such as `Tumakuru`. Qualify
ambiguous names with `Paris, France`, `Paris, Texas, USA` or `Paris, TX, US`.
The keyboard shows all 26 letters and a comma on its first page. Tap **Done**,
**Search names**, then a row. **Details** pages show coordinates, attribution,
feature type and jurisdiction. **Navigate** passes the selected coordinates and
source identifier to the existing navigation engine.

The regional category filter limits searches for facilities to regional data.
Nearby Help uses the validated position and regional POI database exclusively.
Outside its coverage, the device reports the coverage gap. A GeoNames feature
is a representative coordinate. Guidance gives straight-line distance and
bearing only. A feature entry supplies no evidence of trails, safe access,
opening hours or the presence of rescue services.

## Installed snapshot and sources

The selected extract is the **2026-11-21 GeoNames daily dump**. The world ZIP
is 422,568,432 bytes and its UTF-8 TSV member is 1,790,983,619 bytes. SURVIVE-X
streams the TSV directly from the ZIP. The evaluated cities500 alternative was
13,935,407 bytes compressed and 41,821,449 bytes uncompressed. Its settlement
selection would exclude mountains and lakes. The build uses alternate names
and the ASCII spelling supplied with each allCountries row. The separate
196 MiB alternateNamesV2 archive adds language, historical-status and date
metadata that this edition does not index. [Official download directory](https://download.geonames.org/export/dump/) · [Fields and selection criteria](https://download.geonames.org/export/dump/readme.txt)

| Input | SHA-256 |
|---|---|
| [allCountries.zip](https://download.geonames.org/export/dump/allCountries.zip) | `e8166c28796374224bd6291b6094e7ff2532a5ac0e1845d6ca0d02b14e9393c0` |
| [countryInfo.txt](https://download.geonames.org/export/dump/countryInfo.txt) | `79f8f59ea01cbb40438bf1856dd6c2ff201f03f8fc72d0530b2646aaf603ef04` |
| [admin1CodesASCII.txt](https://download.geonames.org/export/dump/admin1CodesASCII.txt) | `2e4867f5397acb056ea26377601b57af37cb4c81399770225018e9e439e91ad3` |
| [featureCodes_en.txt](https://download.geonames.org/export/dump/featureCodes_en.txt) | `d44f129c1cffdeabf759c99fe7ea5b84f615c7f3e7366fb76ccf990f408f6af7` |

GeoNames supplies the source data under CC BY 4.0. SURVIVE-X selects feature
classes, normalizes names for lookup, groups equivalent spellings and indexes
the results. The verified row fixture under `tests/data` is a small excerpt
from these same inputs. Regional data remains in its own database with
© OpenStreetMap contributors attribution and the Open Database License.
[GeoNames license declaration](https://download.geonames.org/export/dump/readme.txt) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) · [OSM attribution](https://www.openstreetmap.org/copyright)

| GeoNames class | Locations |
|---|---:|
| P · Populated places | 5,235,054 |
| H · Hydrography | 2,612,681 |
| T · Landforms | 1,841,892 |
| A · Administrative features | 544,265 |
| L · Areas and localities | 496,223 |
| V · Vegetation | 124,067 |
| U · Undersea features | 15,721 |
| **Total** | **10,869,903** |

The index spans **253 distinct nonempty primary country/territory codes** and
**404 feature codes**. Some features have only secondary country codes. These
are preserved and searchable. Site/building class S and road/rail class R are
excluded. There are **21,182,093 normalized name–place pairs**, including
**10,312,190 additional spellings** beyond the primary keys. Counts exclude
duplicate country-index entries. Two malformed rows were skipped. The importer
encountered zero duplicate accepted IDs in this snapshot. Worldwide coverage
varies by locality and source date. Absence from the index is an unknown result.

## Schema and ranking

- `location` holds one row per GeoNames ID with the original name, WGS84 point,
  feature class/code, primary and secondary country codes, admin1–4 codes,
  population and source modification date.
- `names` stores a Unicode search key, location ID, ranking value, primary
  country and the matched spelling where it differs. Case folding,
  Unicode decomposition, removal of combining marks and whitespace normalization
  operate only on search keys. The original feature name remains available.
- B-tree indexes on `(key,rank,id)` and `(country,key,rank,id)` serve exact
  and prefix ranges. `shared_names` covers explicitly associated countries.
  `country`, `admin` and `feature` hold the official display labels.
  `sources` records each input's URL, retrieval date and SHA-256. This design
  works on SQLite without FTS5.
- Exact names and exact aliases precede prefix hits. Population ranks inhabited
  places within each tier. The number of distinct source names gives a bounded
  prominence score to natural features. Administrative population totals do
  not outrank a city on account of their larger geographic extent. Ties use
  the lexical key and GeoNames ID. A country or admin1 qualifier constrains
  candidates before the result limit. The UI returns up to 30 rows.
- The shared worker owns read-only SQLite connections and reopens a replaced
  database. A generation number protects the active search from stale replies.
  Merging preserves source identity, preferring saved and regional results in
  the same match tier. Cross-source results with the same normalized name,
  category and coordinates rounded to four decimals collapse. A same-name OSM capital city node and
  GeoNames national or first-order capital within 1 km also collapse. Independently
  mapped features at different points can still appear separately.

## Mac launch and offline rebuild

From the project directory, use a private waypoint directory for a trial run.

```sh
scratch=$(mktemp -d)
.venv/bin/python app.py --waypoints "$scratch/waypoints.json" --scale 3
```

The default database is `places_world.db` beside the application. Override it
with `--global-db PATH` or `SURVIVEX_GLOBAL_DB` on Mac or UNO Q. The regional
database still uses its separate option. The app performs no startup download.
A missing world index leaves regional and saved searches available.

The original four inputs are retained locally in
`geonames-sources/2026-11-21/`. For an exact rebuild use those files and check
the hashes above. The public URLs serve rolling daily snapshots. Build into a
fresh output path on a workstation with adequate temporary storage. The
builder uses disk-backed sorting, caps its SQLite page cache, validates
coordinates and identifiers, runs a full SQLite integrity check, and publishes
the completed file only after that check. It refuses to replace an existing
output. For a later snapshot download the four linked inputs, supply their
actual retrieval date and retain their new hashes.

```sh
.venv/bin/python global_places.py geonames-sources/2026-11-21 "$scratch/places_world.db" --retrieved 2026-11-21
.venv/bin/python benchmark_world.py "$scratch/places_world.db"
.venv/bin/python -m unittest test_stage112
```

The test module labels the installed-snapshot checks separately. Fixture tests
run without a worldwide database.

## Distribution and UNO Q installation

The installed SQLite file is **2,957,709,312 bytes** (2.75 GiB). The verified
gzip transfer file is **1,334,027,853 bytes** (1.24 GiB). It contains only the
GeoNames index. The existing Git object store was about 5.8 MiB at review.
Archives, source snapshots and the installed database are excluded from Git.

| Local deliverable | SHA-256 |
|---|---|
| `places_world.db` | `cfcea258c4d94673f566b8721b4f8533e46297e677adb131f659d65a80286404` |
| `places_world.db.gz` | `cddc4cec70a0139a7e70f01deb924aa9b23a6500591e78b95c9c4495c1e54687` |

Keep this attribution document with copies of the GeoNames package.
Copy `places_world.db.gz` by USB or your existing file-transfer workflow to
a **new, empty** writable directory on the board. Allow at least 4.1 GiB free
during unpacking if both copies will be on the device, plus space for Linux,
the model, updates and journey logs. Only the expanded 2.75 GiB file is needed
at runtime. From that new directory, run:

```sh
printf '%s  %s\n' cddc4cec70a0139a7e70f01deb924aa9b23a6500591e78b95c9c4495c1e54687 places_world.db.gz | sha256sum -c - &&
gzip -dc places_world.db.gz > places_world.db.new &&
printf '%s  %s\n' cfcea258c4d94673f566b8721b4f8533e46297e677adb131f659d65a80286404 places_world.db.new | sha256sum -c - &&
chmod 0444 places_world.db.new &&
mv places_world.db.new places_world.db
```

Add `--global-db "$PWD/places_world.db"` to the existing `unoq_app.py`
configuration. Keep `--database` pointing to the regional OSM database and
`--waypoints` pointing to the intended writable store. The existing `--check`
command now reports the world snapshot date or a diagnostic. No board deployment
was performed. For archive regeneration, gzip the same DB with no filename or
timestamp and compression level 1. Verify the expanded checksum on any target.

## Mac verification

Built on ARM64 macOS with Python 3.12.13 and SQLite 3.53.4. A clean build
from the pinned input bytes took **235.75 s**, including index creation and
SQLite `integrity_check`. Peak builder RSS was **93.05 MiB**. A repeated
fixture build with identical inputs produced byte-identical databases. The
installed transfer archive was fully decompressed and hashed to verify the
release database bytes.

The query benchmark measured a fresh SQLite connection per query, followed
by seven repetitions on that connection. First-query times below exclude
connection setup (2.49–5.58 ms). The OS page cache was left under normal macOS
management. These measurements represent cold SQLite connections and warm
repeats; physical cold-storage latency and UNO Q timings remain unmeasured.
The query process peaked at **36.08 MiB RSS**, including Python.

| Query | First match in worldwide index | GeoNames ID | First (ms) | Warm median (ms) |
|---|---|---:|---:|---:|
| Bengaluru, India | Bengaluru | 1277333 | 2.223 | 0.084 |
| Tumkur | Tumkūr | 1254089 | 1.315 | 0.058 |
| Tumakuru | Tumkūr | 1254089 | 0.813 | 0.051 |
| Mysuru | Mysuru | 1262321 | 0.726 | 0.053 |
| Mumbai | Mumbai | 1275339 | 2.262 | 0.081 |
| Kathmandu | Kathmandu | 1283240 | 2.860 | 0.405 |
| Mount Everest | Mount Everest | 1283416 | 2.827 | 0.051 |
| Everest | Mount Everest | 1283416 | 4.622 | 0.131 |
| Tokyo | Tokyo | 1850147 | 7.421 | 0.205 |
| Paris | Paris | 2988507 | 11.059 | 0.197 |
| Paris, Texas, USA | Paris | 4717560 | 12.367 | 0.507 |
| New York, USA | New York City | 5128581 | 9.538 | 0.294 |
| London, UK | London | 2643743 | 8.011 | 0.285 |
| Mount Fuji | Fujiyama | 1864094 | 0.410 | 0.038 |
| Sahara Desert | Sahara | 2212709 | 0.792 | 0.038 |
| Lake Victoria | Lake Victoria | 148996 | 5.296 | 0.163 |
| Bengalur | Bengaluru | 1277333 | 0.482 | 0.052 |
| 東京 | Tokyo | 1850147 | 1.524 | 0.124 |
| san | San Diego | 5391811 | 9.106 | 0.187 |
| a | Å i Åfjord | 3163608 | 145.209 | 77.187 |
| zxq987654 | No match | — | 0.512 | 0.024 |

The slowest of 26 single-letter searches in a separate sweep was `c` at
290.01 ms. Broad prefixes require ranking more indexed candidates. Search
runs on submission in a background worker. In an eight-query run through the
integrated app with Bengaluru OSM enabled, enqueueing took 0.02–0.39 ms and
the complete result list arrived in 2.58–13.80 ms.

With Python sockets blocked, an automated Cocoa/Pygame walkthrough used only
mouse-as-touch at 320×240 to type `paris, texas, usa`, choose the settlement
and open Navigation. The destination was GeoNames 4717560 at 33.66094,
−95.55551. The displayed guidance used the simulator's labeled position.
Regional-only checks returned OSM hospitals in Bengaluru and an outside-coverage
status in Tokyo. Regression checks cover loss of position/heading, stale
requests, read-only access and temporary waypoint persistence.

Stage 11.2 implementation files are `global_places.py`, `places.py`, `app.py`,
`handheld.py`, `unoq_app.py` and `wokwi/serial_bridge.py`. The benchmark and
new tests are `benchmark_world.py`, `test_stage112.py` and
`tests/data/geonames-sample.json`. Packaging guidance and exclusions are in
this document, `README.md` and `.gitignore`.


### Regression results

The complete Python suite passed **73/73** tests. The targeted Stage 11 and
11.2 run passed **16/16**, included in the 73. App self-tests passed **115/115**
assertions and places self-tests passed **31/31**. All four Wokwi native and
serial test scripts passed, including profile 2/3 decoding, checksum, ACK,
restart and resynchronization. The offline rescue dashboard passed in local
Chrome. Wokwi browser interaction and physical UNO Q execution were outside
this verification run.
