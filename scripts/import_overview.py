#!/usr/bin/env python3
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.database import SessionLocal
from app.importers import load_machines_from_source
from app.main import ensure_schema
from app.services import upsert_machines


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python scripts/import_overview.py /path/to/overview.html.txt")
        return 1

    source = Path(sys.argv[1]).expanduser().resolve()
    if not source.exists():
        print(f"File not found: {source}")
        return 1

    machines = load_machines_from_source(source)
    if not machines:
        print("No machine rows found in the source file.")
        return 1

    ensure_schema()
    db = SessionLocal()
    try:
        imported = upsert_machines(db, machines)
    finally:
        db.close()

    print(f"Imported or updated {imported} machine(s) from {source}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
