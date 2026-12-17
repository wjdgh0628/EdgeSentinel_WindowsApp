import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from database.event_repository import EventRepository

p = argparse.ArgumentParser(description="Inspect EdgeSentinel SQLite events")
g = p.add_mutually_exclusive_group()
g.add_argument("--id")
g.add_argument("--date", help="YYYY-MM-DD")
g.add_argument("--class-name")
g.add_argument("--unpublished", action="store_true")
p.add_argument("--limit", type=int, default=10)
a = p.parse_args()

repo = EventRepository(ROOT / "data" / "edgesentinel.db")
if a.id:
    events = [e for e in [repo.get(a.id)] if e]
elif a.date:
    events = repo.by_date(a.date, a.limit)
elif a.class_name:
    events = repo.by_class(a.class_name, a.limit)
elif a.unpublished:
    events = repo.unpublished(a.limit)
else:
    events = repo.recent(a.limit)
for e in events:
    print(e.captured_at, e.event_id, e.class_name, e.confidence, e.snapshot_path)
print(f"{len(events)} event(s)")
