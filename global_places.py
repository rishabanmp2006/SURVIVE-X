"""Build and search an offline GeoNames gazetteer. No network client is used."""
import argparse
import contextlib
from datetime import date
import hashlib
import heapq
import os
from pathlib import Path
import sqlite3
import tempfile
import unicodedata
import zipfile

from places import Place
from navigation import haversine_distance_m

DEFAULT_DB = Path(__file__).with_name("places_world.db")
BASE = "https://download.geonames.org/export/dump/"
SOURCE = "GeoNames"
VERSION = 1
CLASSES = frozenset("APTHLVU")
FILES = ("allCountries.zip", "countryInfo.txt", "admin1CodesASCII.txt", "featureCodes_en.txt")
SCHEMA = """
PRAGMA application_id=1398294350;
PRAGMA user_version=1;
CREATE TABLE sources(file TEXT PRIMARY KEY,url TEXT,sha256 TEXT,retrieved TEXT) WITHOUT ROWID;
CREATE TABLE country(code TEXT PRIMARY KEY,iso3 TEXT,name TEXT) WITHOUT ROWID;
CREATE TABLE admin(code TEXT PRIMARY KEY,name TEXT) WITHOUT ROWID;
CREATE TABLE feature(code TEXT PRIMARY KEY,name TEXT) WITHOUT ROWID;
CREATE TABLE location(id INTEGER PRIMARY KEY,name TEXT,lat REAL,lon REAL,class TEXT,code TEXT,
    country TEXT,admin1 TEXT,admin2 TEXT,admin3 TEXT,admin4 TEXT,population INTEGER,modified TEXT,other_countries TEXT);
CREATE TABLE shared_names(country TEXT,key TEXT,rank INTEGER,id INTEGER,spelling TEXT,
    PRIMARY KEY(country,key,rank,id)) WITHOUT ROWID;
CREATE TABLE names(key TEXT, id INTEGER, rank INTEGER, country TEXT, spelling TEXT);
"""
INDEXES = """
CREATE INDEX name_range ON names(key,rank,id);
CREATE INDEX country_range ON names(country,key,rank,id);
ANALYZE;
"""


def normalize(text):
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", text.casefold())
                            if not unicodedata.combining(c)).split())


def rows(stream):
    """Bound even a malformed unterminated line, without splitting it into records."""
    maximum = 256 * 1024
    while raw := stream.readline(maximum):
        if len(raw) == maximum and not raw.endswith(b"\n"):
            while raw and not raw.endswith(b"\n"):
                raw = stream.readline(maximum)
            yield []
            continue
        try:
            yield raw.decode("utf8").rstrip("\r\n").split("\t")
        except UnicodeDecodeError:
            yield []


def load_source(db, archive):
    skipped = duplicates = count = 0
    with zipfile.ZipFile(archive) as zip_file, zip_file.open("allCountries.txt") as source:
        for row in rows(source):
            if len(row) != 19:
                skipped += 1
                continue
            if row[6] not in CLASSES:
                continue
            try:
                gid, lat, lon = int(row[0]), float(row[4]), float(row[5])
                population = int(row[14]) if row[14] else None
                if (not 0 < gid < 2**63 or not -90 <= lat <= 90 or not -180 <= lon <= 180
                        or not row[1].strip() or (population is not None and not 0 <= population < 2**63)):
                    raise ValueError
            except ValueError:
                skipped += 1
                continue
            inserted = db.execute("INSERT OR IGNORE INTO location VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (gid,row[1],lat,lon,row[6],row[7],row[8],*row[10:14],population,row[18],row[9]))
            if not inserted.rowcount:
                duplicates += 1
                continue
            forms = {}
            for spelling in (row[1], row[2], *row[3].split(",")):
                key = normalize(spelling)
                if key:
                    forms.setdefault(key, None if spelling == row[1] else spelling)
            # Administrative populations aggregate residents of multiple settlements.
            # For natural features, recorded name diversity breaks prominence ties.
            rank = 2
            if row[6] == "P":
                rank = -(population or 0)
            elif row[6] in "THVLU":
                rank = -min(len(forms) * 100, 100000)
            db.executemany("INSERT INTO names VALUES (?,?,?,?,?)",
                           ((key,gid,rank,row[8],spelling) for key,spelling in forms.items()))
            if row[9]:
                countries = sorted(set(row[9].split(",")) - {row[8], ""})
                db.executemany("INSERT INTO shared_names VALUES (?,?,?,?,?)",
                               ((cc,key,rank,gid,spelling) for cc in countries
                                for key,spelling in forms.items()))
            count += 1
    return count, skipped, duplicates


def build(directory, output, retrieved):
    """Build in the destination filesystem and publish a complete, checked file once."""
    directory, output = Path(directory), Path(output)
    date.fromisoformat(retrieved)
    if output.exists():
        raise FileExistsError(output)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".world-build-") as scratch:
        path = Path(scratch) / "world.db"
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-32768;"
                             "PRAGMA temp_store=FILE;" + SCHEMA)
            for file in FILES:
                with (directory/file).open("rb") as source:
                    checksum = hashlib.file_digest(source, "sha256").hexdigest()
                db.execute("INSERT INTO sources VALUES (?,?,?,?)", (file,BASE+file,checksum,retrieved))
            for file, table, columns in ((FILES[1],"country",(0,1,4)), (FILES[2],"admin",(0,1)),
                                         (FILES[3],"feature",(0,1))):
                with (directory/file).open("rb") as source:
                    records = (tuple(row[i] for i in columns) for row in rows(source)
                               if len(row) > max(columns) and row[0] and not row[0].startswith("#"))
                    db.executemany(f"INSERT INTO {table} VALUES ({','.join('?' for _ in columns)})", records)
            stats = load_source(db, directory/FILES[0])
            if not stats[0]:
                raise ValueError("No valid GeoNames locations")
            db.commit()
            print(f"Indexed source rows {stats} (locations, malformed, duplicate IDs)", flush=True)
            db.executescript(INDEXES)
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Gazetteer failed integrity check")
        os.link(path, output)
    return stats



class Gazetteer:
    def __init__(self, path):
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        self.db = sqlite3.connect(uri, uri=True)
        try:
            if (self.db.execute("PRAGMA application_id").fetchone()[0] != 1398294350
                    or self.db.execute("PRAGMA user_version").fetchone()[0] != VERSION):
                raise ValueError("Unsupported worldwide database")
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA cache_size=-8192")
            source = self.db.execute("SELECT retrieved FROM sources WHERE file='allCountries.zip'").fetchone()
            if not source:
                raise ValueError("Missing GeoNames snapshot metadata")
            self.retrieved = source[0]
            self.countries = {}
            self.country_codes = {"uk":"GB"}
            for code, iso3, name in self.db.execute("SELECT * FROM country"):
                self.countries[code] = name
                for term in (code, iso3, name):
                    self.country_codes[normalize(term)] = code
            self.admins = dict(self.db.execute("SELECT code,name FROM admin"))
            self.features = dict(self.db.execute("SELECT code,name FROM feature"))
        except BaseException:
            self.close()
            raise

    def close(self):
        self.db.close()

    def search(self, query, limit=30, settlements=False):
        """Comma qualifiers use country name/ISO and first-order division name/code."""
        if not 1 <= limit <= 100:
            raise ValueError("Invalid search limit")
        words = [normalize(part) for part in query[:256].split(",")]
        key = words.pop(0)
        if not key or any(not part for part in words):
            return []
        country = self.country_codes.get(words[-1]) if words else None
        if country:
            words.pop()
        if len(words) > 1:
            return []
        clauses, params = [], []
        if country:
            clauses.append("n.country=?")
            params.append(country)
        if settlements:
            clauses.append("l.class='P'")
        if words:
            divisions = [code for code, name in self.admins.items()
                         if (not country or code.startswith(country+"."))
                         and words[0] in (normalize(name), normalize(code.partition(".")[2]))]
            if not divisions:
                return []
            clauses.append("l.country||'.'||l.admin1 IN (" + ",".join("?" for _ in divisions) + ")")
            params.extend(divisions)
        filters = "".join(" AND "+condition for condition in clauses)
        seen, results = set(), []
        for tier, predicate, args in ((0,"n.key=?", [key]), (1,"n.key>? AND n.key<?", [key,key+chr(0x10ffff)])):
            # Rank candidate IDs in the covering name index before fetching coordinates.
            # Qualifiers that depend on the location must be applied before LIMIT.
            join = " CROSS JOIN location l ON l.id=n.id" if words or settlements else ""
            select = "SELECT n.id,n.spelling,n.rank,n.key FROM "
            tail = " n"+join+" WHERE "+predicate+filters
            sql = select+"names"+tail
            bindings = [*args,*params]
            if country:
                sql += " UNION ALL "+select+"shared_names"+tail
                bindings *= 2
            sql += " ORDER BY 3,4,1 LIMIT ?"
            for gid, matched, _, _ in self.db.execute(sql, (*bindings,limit*4)):
                if gid in seen:
                    continue
                seen.add(gid)
                record = self.db.execute("SELECT * FROM location WHERE id=?", (gid,)).fetchone()
                place = self.place(record)
                place.match_tier = tier
                place.metadata["matched_name"] = matched or place.name
                results.append(place)
                if len(results) == limit:
                    return results
        return results

    def place(self, r):
        cc = r["country"]
        country = self.countries.get(cc, cc)
        region = self.admins.get(cc+"."+r["admin1"], "")
        countries = [country] if country else []
        countries.extend(self.countries.get(other,other) for other in r["other_countries"].split(",")
                         if other and other != cc)
        feature = self.features.get(r["class"]+"."+r["code"], r["code"])
        if r["code"] in ("PPLC","PPLA","PPLA2","PPLA3","PPLA4","PPL"):
            feature = "Settlement"
        metadata = {field:r[field] for field in ("class","code","country","admin1","admin2","admin3",
                                                  "admin4","population","modified","other_countries")}
        metadata.update(geonames_id=r["id"], country_name=country, admin_name=region)
        return Place(r["id"],r["name"],r["lat"],r["lon"],feature,SOURCE,
                     metadata=metadata, original_name=r["name"], extracted_at=self.retrieved,
                     region_id=", ".join(filter(None,(region,*countries))), catalog="global")


def saved_matches(waypoints, query):
    key = normalize(query)
    if not key:
        return []
    def candidates():
        for wp in waypoints:
            name = normalize(wp.name)
            if name.startswith(key):
                yield Place(wp.place_id, wp.display_name, wp.lat, wp.lon, wp.description or "Waypoint",
                            wp.source, metadata=wp.provenance, catalog="saved", saved_name=wp.name,
                            match_tier=int(name != key))
    return heapq.nsmallest(30, candidates(), key=lambda p: (p.match_tier,p.name.casefold()))


def same_place(a, b):
    if a.id is not None and (a.source, a.id) == (b.source, b.id):
        return True
    if a.source == b.source or a.category.casefold() != b.category.casefold():
        return False
    if normalize(a.saved_name or a.name) != normalize(b.saved_name or b.name):
        return False
    if (round(a.lat,4), round(a.lon,4)) == (round(b.lat,4), round(b.lon,4)):
        return True
    regional, gazetteer = (a,b) if a.source == "OpenStreetMap" else (b,a)
    if regional.source != "OpenStreetMap" or gazetteer.source != SOURCE:
        return False
    tags = (regional.metadata or {}).get("tags", {})
    feature = gazetteer.metadata or {}
    # A capital's OSM node and its GeoNames seat can use different city centres.
    return (tags.get("place") == "city" and tags.get("capital") in ("yes","2","4")
            and feature.get("code") in ("PPLC","PPLA")
            and haversine_distance_m(a.lat,a.lon,b.lat,b.lon) <= 1000)


def merge_results(saved, regional, worldwide, limit=30):
    from itertools import chain
    ordered = sorted(chain(saved,regional,worldwide), key=lambda p:p.match_tier)
    result = []
    for place in ordered:
        if not any(same_place(place, previous) for previous in result):
            result.append(place)
            if len(result) == limit:
                break
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--retrieved", required=True, help="ISO date when the source snapshot was downloaded")
    args = cli.parse_args()
    build(args.directory, args.output, args.retrieved)
