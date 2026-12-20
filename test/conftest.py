import atexit
import os
import sqlite3
import tempfile
from pathlib import Path


os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("APP_BASE_URL", "http://testserver")
os.environ.setdefault("COOKIE_SECURE", "false")
os.environ.setdefault("LIBRARY_ADMIN_EMAIL", "admin@library.com")
os.environ.setdefault("LIBRARY_ADMIN_PASSWORD", "TestOnlyAdminPassword-2026!")

import database

source_path = Path(database.DB_PATH)
test_path = Path(tempfile.gettempdir()) / f"library-tests-{os.getpid()}.sqlite3"
source_books = []
if source_path.is_file():
    source = sqlite3.connect(source_path)
    try:
        source.row_factory = sqlite3.Row
        if source.execute("SELECT COUNT(*) FROM books WHERE book_id LIKE 'B-%'").fetchone()[0] >= 200:
            source_books = [dict(row) for row in source.execute(
                "SELECT * FROM books WHERE book_id LIKE 'B-%'"
            )]
    finally:
        source.close()

original_seed_catalog = database.seed_catalog
if source_books:
    database.seed_catalog = lambda _connection: None
database.DB_PATH = test_path
database.ensure_book_codes = lambda _connection: None
database.initialize_database()
if source_books:
    columns = list(source_books[0])
    placeholders = ",".join("?" for _ in columns)
    column_names = ",".join(f'"{column}"' for column in columns)
    connection = database.get_connection()
    try:
        connection.executemany(
            f"INSERT INTO books({column_names}) VALUES({placeholders})",
            [[book[column] for column in columns] for book in source_books],
        )
        connection.commit()
    finally:
        connection.close()
else:
    database.seed_catalog = original_seed_catalog


def _remove_test_database():
    for suffix in ("", "-journal", "-shm", "-wal"):
        Path(f"{database.DB_PATH}{suffix}").unlink(missing_ok=True)


atexit.register(_remove_test_database)
