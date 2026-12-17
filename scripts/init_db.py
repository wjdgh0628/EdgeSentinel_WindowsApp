import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from database.db import init_db

db_path = ROOT / "data" / "edgesentinel.db"
init_db(db_path)
print(f"DB ready: {db_path}")
