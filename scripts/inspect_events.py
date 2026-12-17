import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from database.db import connect
from database.event_repository import EventRepository

p = argparse.ArgumentParser(description="Inspect EdgeSentinel SQLite events")
g = p.add_mutually_exclusive_group()
g.add_argument("--id")
g.add_argument("--date", help="YYYY-MM-DD")
g.add_argument("--class-name")
g.add_argument("--unpublished", action="store_true")
g.add_argument("--pending-uplink", action="store_true")
p.add_argument("--limit", type=int, default=10)
a = p.parse_args()

db_path = ROOT / "data" / "edgesentinel.db"
repo = EventRepository(db_path)
if a.id:
    events = [e for e in [repo.get(a.id)] if e]
elif a.date:
    events = repo.by_date(a.date, a.limit)
elif a.class_name:
    events = repo.by_class(a.class_name, a.limit)
elif a.unpublished:
    events = repo.unpublished(a.limit)
elif a.pending_uplink:
    events = repo.pending_uplink(a.limit)
else:
    events = repo.recent(a.limit)

uplinked_ids = set()
if events:
    placeholders = ",".join("?" for _ in events)
    with connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT event_id FROM events WHERE uplink_forwarded_at IS NOT NULL AND event_id IN ({placeholders})",
            [e.event_id for e in events],
        ).fetchall()
        uplinked_ids = {r["event_id"] for r in rows}

for e in events:
    up_state = "uplinked" if e.event_id in uplinked_ids else "pending_uplink"
    print(e.captured_at, e.event_id, e.source, e.class_name, e.confidence, up_state, e.snapshot_path)
print(f"{len(events)} event(s)")
