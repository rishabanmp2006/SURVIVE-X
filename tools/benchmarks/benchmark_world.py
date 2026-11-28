"""Measure offline GeoNames queries with cold SQLite connections and warm repeats."""
import argparse
import contextlib
import json
from pathlib import Path
import resource
import statistics
import sys
import time

_REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from global_places import DEFAULT_DB, Gazetteer

QUERIES = ("Bengaluru, India", "Tumkur", "Tumakuru", "Mysuru", "Mumbai", "Kathmandu",
           "Mount Everest", "Everest", "Tokyo", "Paris", "Paris, Texas, USA", "New York, USA",
           "London, UK", "Mount Fuji", "Sahara Desert", "Lake Victoria", "Bengalur",
           "東京", "san", "a", "zxq987654")


def timed(fn):
    start = time.perf_counter_ns()
    value = fn()
    return value, round((time.perf_counter_ns() - start)/1e6, 3)


def measure(path):
    samples = []
    for query in QUERIES:
        gazetteer, opening = timed(lambda: Gazetteer(path))
        with contextlib.closing(gazetteer):
            hits, first = timed(lambda: gazetteer.search(query))
            warm = [timed(lambda: gazetteer.search(query))[1] for _ in range(7)]
        samples.append(dict(query=query, connection_ms=opening, first_ms=first,
                            warm_median_ms=statistics.median(warm), count=len(hits),
                            first_ids=[p.id for p in hits[:3]],
                            first_name=hits[0].name if hits else None))
    with contextlib.closing(Gazetteer(path)) as gazetteer:
        broad = {chr(c):timed(lambda: gazetteer.search(chr(c)))[1] for c in range(97,123)}
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return dict(database=str(path), bytes=path.stat().st_size, queries=samples,
                single_letter_ms=broad, peak_rss_bytes=rss if sys.platform=="darwin" else rss*1024)


if __name__ == "__main__":
    from pathlib import Path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database",type=Path,nargs="?",default=DEFAULT_DB)
    print(json.dumps(measure(parser.parse_args().database),indent=2,ensure_ascii=False))
