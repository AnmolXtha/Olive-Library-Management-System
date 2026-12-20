import os
import sqlite3
from datetime import datetime
from pathlib import Path

from database import DB_PATH


PROJECT_DIR = Path(__file__).parent
WEB_DIR = PROJECT_DIR / "web"


def create_database_backup(destination_dir=None):
    source_path = Path(DB_PATH).resolve()
    if not source_path.is_file():
        raise FileNotFoundError("Library database does not exist")
    backup_dir = Path(
        destination_dir or os.getenv("LIBRARY_BACKUP_DIR") or PROJECT_DIR / "backups"
    ).expanduser().resolve()
    try:
        backup_dir.relative_to(WEB_DIR.resolve())
    except ValueError:
        pass
    else:
        raise ValueError("Database backups must be stored outside the public web directory")

    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%S%fZ")
    destination = backup_dir / f"library-{stamp}.sqlite3"
    with sqlite3.connect(source_path) as source, sqlite3.connect(destination) as target:
        source.backup(target)
    with sqlite3.connect(destination) as check:
        result = check.execute("PRAGMA integrity_check").fetchone()[0]
    if result != "ok":
        destination.unlink(missing_ok=True)
        raise sqlite3.DatabaseError("Database backup failed its integrity check")
    if os.name != "nt":
        destination.chmod(0o600)
    return destination
