# SURVIVE-X — Spatial Data & Gazetteer Store

SURVIVE-X operates entirely offline in disaster and remote survival conditions where cell towers, internet connectivity, and cloud APIs are unavailable. All spatial search, emergency point-of-interest indexing, and waypoint persistence are handled locally using optimized SQLite databases and atomic JSON stores.

---

## 1. Database Architecture

```
SURVIVE-X/
├── places.db                 # Default active regional database (Bengaluru test / demo region)
├── places_bengaluru.db       # Complete regional database (~1,200 km², ~2.4 MB)
├── places_world.db           # Global offline gazetteer (GeoNames 12M+ records, ~2.9 GB)
└── waypoints.json            # User saved waypoints & active destination
```

---

## 2. Regional Place Database (`places.db`, `places_bengaluru.db`)

The regional database stores critical infrastructure locations extracted from OpenStreetMap (OSM):
- **Emergency Resources**: Hospitals, clinics, pharmacies, drinking water sources, police stations, fire stations, communication towers, power stations, shelters.
- **Natural Features**: Springs, peaks, passes, campsites, rivers.

### Database Schema

```sql
-- Spatial R*Tree Index for fast bounding box & radius queries
CREATE VIRTUAL TABLE idx_places_rtree USING rtree(
    id, min_lat, max_lat, min_lon, max_lon
);

-- Place Details Table
CREATE TABLE places (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    sub_category TEXT,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    elevation REAL,
    metadata TEXT  -- JSON string containing tags, emergency phone, aliases
);

-- Full-Text Search (FTS5) for typo-tolerant place matching
CREATE VIRTUAL TABLE places_fts USING fts5(
    name, category, sub_category, content='places', content_rowid='id'
);
```

### Query Performance
- Bounding-box search within 25 km radius: **< 1.5 ms**
- FTS5 keyword prefix search across 50,000+ entities: **< 2.5 ms**
- SQLite cache size limited to 4 MB to minimize memory footprint on embedded Linux.

---

## 3. Global Gazetteer (`places_world.db`)

For worldwide navigation without cellular network access, SURVIVE-X integrates a pre-compiled SQLite version of the **GeoNames** global geographical database:
- **Coverage**: 12+ million populated places, natural features, administrative divisions, and transport hubs across all 240+ countries.
- **Size**: ~2.9 GB compressed on disk.
- **Cold-Start Latency**: < 15 ms via prefix B-tree index.
- **Runtime Footprint**: Employs SQLite memory mapping (`mmap_size=268435456`) and bounded statement caching to maintain host memory usage under 60 MB native RSS.

---

## 4. Waypoint Storage (`waypoints.json`)

User waypoints, bearings, and active navigation targets are persisted in `waypoints.json`.

### Schema Specification
```json
{
  "active_waypoint": "Camp Alpha",
  "waypoints": [
    {
      "name": "Camp Alpha",
      "lat": 12.9715987,
      "lon": 77.5945627,
      "description": "Basecamp water supply and shelter",
      "created_at": 1732789123.45
    },
    {
      "name": "Emergency Cache",
      "lat": 12.9824000,
      "lon": 77.6102000,
      "description": "Sealed medical kit and VHF radio",
      "created_at": 1732789450.12
    }
  ]
}
```

### Safety & Atomic Persistence
To ensure that battery loss, hardware reset, or sudden shutdown never corrupts the waypoint file:
1. Writes are always directed to a temporary file in the same directory (`waypoints.json.tmp.<pid>`).
2. The file is flushed to physical storage using `os.fsync()`.
3. The temporary file is atomically renamed over `waypoints.json` using `os.replace()`.
4. If an invalid or corrupted file is encountered at startup, SURVIVE-X preserves the corrupted file for recovery and falls back to a clean empty store without crashing.

---

## 5. Generating & Updating Regional Data

To compile custom regional data for a different geographical zone, use `tools/data/import_places.py`:

```bash
# Fetch and build regional database for custom coordinates:
python tools/data/import_places.py \
  --bbox 12.70 77.45 13.05 77.75 \
  --output data/places_custom.db \
  --region "Custom Mountain Region"
```
