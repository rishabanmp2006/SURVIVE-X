"""Source-row fixtures run everywhere. Installed-world checks run separately."""
import concurrent.futures
import contextlib
import io
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
import threading
import time
import tracemalloc
import unittest
from unittest.mock import patch
import zipfile

import app
import global_places as world
from places import Place, PlacesDatabase

SAMPLE = (Path(__file__).resolve().parent / "data" / "geonames-sample.json") if (Path(__file__).resolve().parent / "data" / "geonames-sample.json").exists() else (Path(__file__).resolve().parent / "tests" / "data" / "geonames-sample.json")


class GazetteerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        records = json.loads(SAMPLE.read_text())
        for name in world.FILES[1:]:
            (cls.root/name).write_text("\n".join(records[name])+"\n")
        rows = records["allCountries.txt"]
        invalid = rows[0].split("\t")
        invalid[4] = "nan"
        with zipfile.ZipFile(cls.root/world.FILES[0],"w") as archive:
            archive.writestr("allCountries.txt","\n".join([*rows,rows[0],"\t".join(invalid),"broken"])+"\n")
        cls.path = cls.root/"world.db"
        cls.stats = world.build(cls.root,cls.path,"2026-11-21")

    def catalog(self):
        g = world.Gazetteer(self.path)
        self.addCleanup(g.close)
        return g

    def ui(self, path=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        with contextlib.closing(PlacesDatabase(root/"region.db")) as db:
            db.populate_synthetic_fixtures()
        ui = app.SURVIVEXApp(str(root/"waypoints"), str(root/"region.db"), handheld=True,
                              async_search=True, global_db=path or self.path)
        self.addCleanup(ui.close)
        return ui

    def settle(self, ui):
        deadline = time.monotonic()+4
        while ui.search_busy or ui.handheld.write is not None:
            ui.tick()
            if time.monotonic()>deadline:
                self.fail("Worker did not finish")
            time.sleep(.001)

    def test_real_source_rows_and_qualifiers(self):
        g = self.catalog()
        for q, gid in (("Bangalore",1277333),("Tumkur",1254089),("Tumakuru",1254089),
                       ("東京",1850147),("Tokyo",1850147),("Paris, TX, USA",4717560),
                       ("Paris, Île-de-France, FR",2988507),("Mount Everest",1283416),("Mount Everest, China",1283416),
                       ("Sahara Desert",2212709),("Mount Fuji",1864094),("Lake Victoria",148996),("Bombay",1275339)):
            with self.subTest(q=q):
                self.assertEqual(g.search(q)[0].id,gid)
        self.assertEqual({p.id for p in g.search("pArIs")},{2988507,4717560})
        self.assertEqual(g.search("bEngA")[0].id,1277333)
        for q in ("","   ","zzxx777", "Paris, nonexistent", "Tokyo, FR"):
            self.assertFalse(g.search(q))
        self.assertEqual(g.search("Tumakuru")[0].match_tier,0)
        self.assertEqual(g.search("Sahara Desert")[0].category,"desert")

    def test_integrity_bounds_and_repeatable_build(self):
        g = self.catalog()
        self.assertEqual(self.stats[1:], (2,1))
        self.assertEqual(g.db.execute("pragma integrity_check").fetchone()[0],"ok")
        with self.assertRaises(sqlite3.OperationalError):
            g.db.execute("delete from names")
        plan = g.db.execute("explain query plan select id from names where key>=? and key<?",
                            ("beng","benh")).fetchall()
        self.assertIn("name_range"," ".join(row[3] for row in plan))
        repeat = self.root/"repeat.db"
        world.build(self.root,repeat,"2026-11-21")
        self.assertEqual(repeat.read_bytes(),self.path.read_bytes())
        source = io.BytesIO(b"x"*700000+b"\nok\trow\n")
        self.assertEqual(list(world.rows(source)),[[],["ok","row"]])

    def test_streaming_import_memory(self):
        # Repeat a wide source row to make the input much larger than the Python heap.
        first = json.loads(SAMPLE.read_text())["allCountries.txt"][0].split("\t")
        first[3] = "A"*4096
        row = ("\t".join(first)+"\n").encode()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"rows.zip"
            with zipfile.ZipFile(path,"w",compression=zipfile.ZIP_DEFLATED) as archive:
                with archive.open("allCountries.txt","w") as stream:
                    for _ in range(3000):
                        stream.write(row)
            with contextlib.closing(sqlite3.connect(":memory:")) as db:
                db.executescript(world.SCHEMA)
                tracemalloc.start()
                try:
                    self.assertEqual(world.load_source(db,path), (1,0,2999))
                    self.assertLess(tracemalloc.get_traced_memory()[1], 2*1024**2)
                finally:
                    tracemalloc.stop()

    def test_merge_keeps_different_features_and_prioritizes_exact(self):
        global_hit = self.catalog().search("Paris, FR")[0]
        regional = Place(1,"Paris",global_hit.lat,global_hit.lon,"settlement","OpenStreetMap")
        clinic = Place(2,"Paris",global_hit.lat,global_hit.lon,"clinic","OpenStreetMap")
        prefix = Place(3,"Paris Village",1,1,"settlement","OpenStreetMap",match_tier=1)
        results = world.merge_results([], [prefix,regional,clinic], [global_hit])
        self.assertEqual(results,[regional,clinic,prefix])
        self.assertNotEqual(regional.result_key, global_hit.result_key)

    def test_missing_world_keeps_regional_and_saved(self):
        ui = self.ui(self.root/"missing")
        ui.places_query = "Camp"
        ui.execute_places_name_search()
        self.settle(ui)
        self.assertEqual(ui.world_status,"World index missing")
        self.assertIn("regional",{p.catalog for p in ui.places_results})
        self.assertIn("saved",{p.catalog for p in ui.places_results})
        self.assertFalse((self.root/"missing").exists())
        ui.set_manual_coordinates(0,0)
        ui.execute_places_nearby_search()
        self.settle(ui)
        self.assertFalse(ui.places_results)
        self.assertEqual(ui.places_coverage,"OUTSIDE COVERAGE")

    def test_new_query_wins_during_worker_search(self):
        ui = self.ui()
        entered, resume = threading.Event(), threading.Event()
        original = ui.search_in_worker
        def delayed(path, request):
            entered.set()
            resume.wait(3)
            return original(path,request)
        with patch.object(ui,"search_in_worker",delayed):
            ui.places_query = "Tokyo"
            ui.execute_places_name_search()
            self.assertTrue(entered.wait(1))
            ui.places_query = "Paris, TX, US"
            ui.execute_places_name_search()
            resume.set()
            self.settle(ui)
        self.assertEqual([p.id for p in ui.places_results],[4717560])
        cached = ui.world_db
        ui.places_query = "Mount Everest"
        ui.execute_places_name_search()
        self.settle(ui)
        self.assertIs(cached,ui.world_db)

    def test_touch_destination_provenance_and_safety(self):
        ui = self.ui()
        display = app.HeadlessDisplayAdapter()
        stamp = 0
        def tap(command):
            nonlocal stamp
            ui.render(display)
            x,y,w,h,_ = next(t for t in ui.handheld.targets if t[-1] == command)
            stamp += 1
            for phase in ("down","up"):
                ui.handheld.contact(phase,x+w//2,y+h//2,stamp)
        with patch.object(socket,"socket",side_effect=AssertionError("Unexpected runtime network")):
            tap("nav");tap("find");tap("query")
            ui.render(display)
            self.assertTrue(all(("char", chr(c)) in [t[-1] for t in ui.handheld.targets] for c in range(97,123)))
            for ch in "paris, texas, usa":
                tap(("char",ch))
            tap("done");tap("search")
            self.settle(ui)
            hit = ui.places_results[0]
            tap(("place",hit.result_key,ui.search_generation))
            tap("navigate_place")
            self.settle(ui)
            wp = ui.waypoint_mgr.get_active_waypoint()
            self.assertEqual((wp.source,wp.place_id,wp.lat,wp.lon),(world.SOURCE,4717560,hit.lat,hit.lon))
            self.assertEqual(wp.provenance["metadata"]["country"],"US")
            self.assertEqual(ui.current_screen,app.Screen.NAVIGATION)
            ui.sim_compass_available=False
            self.assertIsNone(ui.navigation_state().to_destination(wp).turn_angle_deg)
            ui.sim_has_fix=False
            self.assertIsNone(ui.navigation_state().to_destination(wp).distance_m)


@unittest.skipUnless(world.DEFAULT_DB.is_file(),"Full GeoNames snapshot is not installed")
class InstalledWorldTests(unittest.TestCase):
    def test_installed_snapshot_offline_concurrent_readers(self):
        def lookup(query):
            with contextlib.closing(world.Gazetteer(world.DEFAULT_DB)) as g:
                return g.search(query)
        queries = ("Paris, Texas, USA","Tokyo, Japan","Sahara Desert","Mount Everest","Mount Fuji","Lake Victoria")
        with patch.object(socket,"socket",side_effect=AssertionError("Unexpected runtime network")):
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                hits = list(pool.map(lookup,queries))
        for query, rows in zip(queries,hits):
            self.assertTrue(rows,query)
        self.assertEqual(hits[0][0].id,4717560)
        self.assertEqual(hits[1][0].id,1850147)
        for group in hits[2:]:
            self.assertTrue(any(p.metadata["class"] in ("T","H") for p in group))

    def test_real_snapshot_aliases_and_regional_poi_boundary(self):
        with contextlib.closing(world.Gazetteer(world.DEFAULT_DB)) as db:
            for query, gid in (("Bengaluru",1277333),("Tumakuru",1254089),("Tumkur",1254089),
                               ("Mysuru",1262321),("Mumbai",1275339),("Kathmandu",1283240),
                               ("Everest",1283416),("New York, USA",5128581),("London, UK",2643743)):
                with self.subTest(query=query):
                    self.assertIn(gid, {p.id for p in db.search(query)})
            self.assertTrue({4717560,2988507}.issubset({p.id for p in db.search("Paris")}))

        with tempfile.TemporaryDirectory() as tmp, patch.object(socket,"socket",side_effect=AssertionError("Network")):
            with contextlib.closing(app.SURVIVEXApp(str(Path(tmp)/"wp"), handheld=True,
                                                   global_db=world.DEFAULT_DB)) as ui:
                ui.set_manual_coordinates(12.9716,77.5946)
                ui.places_query = "Bengaluru"
                ui.execute_places_name_search()
                city = [p for p in ui.places_results if p.name=="Bengaluru" and p.category.casefold()=="settlement"]
                self.assertEqual(len(city),1)
                ui.places_selected_cat_idx=ui.places_categories.index("hospital")
                ui.execute_places_nearby_search()
                self.assertTrue(ui.places_results)
                self.assertTrue(all(p.source=="OpenStreetMap" and p.category=="hospital" for p in ui.places_results))
                ui.set_manual_coordinates(35.6895,139.69171)
                ui.execute_places_nearby_search()
                self.assertEqual(ui.places_coverage,"OUTSIDE COVERAGE")
                self.assertFalse(ui.places_results)
