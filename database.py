import hashlib
import os
import re
import secrets
import sqlite3
from datetime import datetime
from pathlib import Path


DB_PATH = Path(__file__).parent / "library.db"
PASSWORD_ITERATIONS = 600_000
LEGACY_PASSWORD_ITERATIONS = 120_000


def get_connection():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def table_columns(connection, table):
    return {row["name"] for row in connection.execute(f'PRAGMA table_info("{table}")')}


def add_column(connection, table, name, definition):
    if name not in table_columns(connection, table):
        connection.execute(f'ALTER TABLE "{table}" ADD COLUMN {name} {definition}')


def initialize_database():
    with get_connection() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL
            );
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'student',
                created_at TEXT NOT NULL,
                borrowing_limit INTEGER NOT NULL DEFAULT 5,
                is_active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS auth_sessions (
                session_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_auth_sessions_expiry ON auth_sessions(expires_at);
            CREATE TABLE IF NOT EXISTS login_attempts (
                attempt_key TEXT PRIMARY KEY,
                attempts INTEGER NOT NULL,
                window_started_at TEXT NOT NULL,
                locked_until TEXT
            );
            CREATE TABLE IF NOT EXISTS password_reset_tokens (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                used_at TEXT,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_password_reset_user
                ON password_reset_tokens(user_id,created_at);
            CREATE TABLE IF NOT EXISTS security_settings (
                name TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS books (
                book_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                author TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'available',
                category TEXT NOT NULL DEFAULT 'General',
                description TEXT NOT NULL DEFAULT '',
                publication_year INTEGER,
                cover_url TEXT NOT NULL DEFAULT '',
                added_at TEXT NOT NULL,
                isbn TEXT NOT NULL DEFAULT '',
                publisher TEXT NOT NULL DEFAULT '',
                total_copies INTEGER NOT NULL DEFAULT 1,
                available_copies INTEGER NOT NULL DEFAULT 1,
                ebook_url TEXT NOT NULL DEFAULT '',
                popularity INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS digital_books (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider TEXT NOT NULL CHECK(provider='project_gutenberg'),
                provider_id TEXT NOT NULL,
                title TEXT NOT NULL,
                author TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT 'Uncategorized',
                cover_url TEXT NOT NULL DEFAULT '',
                provider_url TEXT NOT NULL,
                formats_json TEXT NOT NULL DEFAULT '{}',
                publication_year INTEGER,
                language TEXT NOT NULL DEFAULT '',
                download_count INTEGER NOT NULL DEFAULT 0,
                rights_status TEXT NOT NULL CHECK(rights_status='public_domain_us'),
                metadata_source TEXT NOT NULL DEFAULT 'Project Gutenberg',
                synced_at TEXT NOT NULL,
                UNIQUE(provider,provider_id)
            );
            CREATE INDEX IF NOT EXISTS idx_digital_books_title
                ON digital_books(title,author);
            CREATE INDEX IF NOT EXISTS idx_digital_books_category
                ON digital_books(category);
            CREATE TABLE IF NOT EXISTS digital_reading_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                digital_book_id INTEGER NOT NULL,
                first_read_at TEXT NOT NULL,
                last_read_at TEXT NOT NULL,
                read_count INTEGER NOT NULL DEFAULT 1,
                UNIQUE(user_id,digital_book_id),
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY(digital_book_id) REFERENCES digital_books(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_digital_history_user
                ON digital_reading_history(user_id,last_read_at DESC);
            CREATE TABLE IF NOT EXISTS loans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                book_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                borrowed_at TEXT,
                due_at TEXT,
                returned_at TEXT,
                requested_at TEXT NOT NULL,
                request_status TEXT NOT NULL DEFAULT 'pending',
                return_status TEXT NOT NULL DEFAULT 'none',
                return_requested_at TEXT,
                approved_at TEXT,
                rejected_reason TEXT,
                fine REAL NOT NULL DEFAULT 0,
                FOREIGN KEY(book_id) REFERENCES books(book_id),
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS reservations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                book_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                expires_at TEXT,
                UNIQUE(book_id, user_id),
                FOREIGN KEY(book_id) REFERENCES books(book_id),
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                is_read INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                dedupe_key TEXT UNIQUE,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS notification_preferences (
                user_id INTEGER PRIMARY KEY,
                email_enabled INTEGER NOT NULL DEFAULT 1,
                issue_confirmation INTEGER NOT NULL DEFAULT 1,
                return_confirmation INTEGER NOT NULL DEFAULT 1,
                due_reminders INTEGER NOT NULL DEFAULT 1,
                overdue_alerts INTEGER NOT NULL DEFAULT 1,
                reservation_alerts INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS email_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recipient TEXT NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                event_key TEXT UNIQUE NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT NOT NULL,
                last_error TEXT,
                created_at TEXT NOT NULL,
                sent_at TEXT
            );
            CREATE TABLE IF NOT EXISTS reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                book_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
                comment TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                UNIQUE(book_id, user_id),
                FOREIGN KEY(book_id) REFERENCES books(book_id),
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS activity_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_id INTEGER,
                action TEXT NOT NULL,
                details TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(admin_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS user_preferences (
                user_id INTEGER PRIMARY KEY,
                favorite_categories TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS book_interactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                book_id TEXT NOT NULL,
                interaction_type TEXT NOT NULL,
                weight REAL NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id),
                FOREIGN KEY(book_id) REFERENCES books(book_id)
            );
            CREATE TABLE IF NOT EXISTS book_codes (
                book_id TEXT PRIMARY KEY,
                barcode TEXT UNIQUE NOT NULL,
                qr_payload TEXT UNIQUE NOT NULL,
                qr_image_url TEXT NOT NULL,
                barcode_image_url TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(book_id) REFERENCES books(book_id)
            );
            CREATE TABLE IF NOT EXISTS qr_scans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                book_id TEXT NOT NULL,
                admin_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                student_id INTEGER,
                loan_id INTEGER,
                created_at TEXT NOT NULL,
                FOREIGN KEY(book_id) REFERENCES books(book_id),
                FOREIGN KEY(admin_id) REFERENCES users(id)
            );
            """
        )

        loan_columns = {row["name"]: row for row in connection.execute('PRAGMA table_info("loans")')}
        if loan_columns.get("borrowed_at") and loan_columns["borrowed_at"]["notnull"] == 1:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS loans_v2 (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    book_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    borrowed_at TEXT,
                    due_at TEXT,
                    returned_at TEXT,
                    requested_at TEXT NOT NULL,
                    request_status TEXT NOT NULL DEFAULT 'pending',
                    return_status TEXT NOT NULL DEFAULT 'none',
                    return_requested_at TEXT,
                    approved_at TEXT,
                    rejected_reason TEXT,
                    fine REAL NOT NULL DEFAULT 0,
                    FOREIGN KEY(book_id) REFERENCES books(book_id),
                    FOREIGN KEY(user_id) REFERENCES users(id)
                );
                """
            )
            old_columns = table_columns(connection, "loans")
            if "requested_at" in old_columns:
                connection.execute(
                    """INSERT INTO loans_v2
                    (id,book_id,user_id,borrowed_at,due_at,returned_at,requested_at,
                     request_status,return_status,return_requested_at,approved_at,rejected_reason,fine)
                    SELECT id,book_id,user_id,borrowed_at,due_at,returned_at,
                    COALESCE(requested_at,datetime('now')),'approved',COALESCE(return_status,'none'),
                    return_requested_at,approved_at,rejected_reason,COALESCE(fine,0)
                    FROM loans"""
                )
            else:
                connection.execute(
                    """INSERT INTO loans_v2
                    (id,book_id,user_id,borrowed_at,due_at,returned_at,requested_at,
                     request_status,return_status,return_requested_at,approved_at,rejected_reason,fine)
                    SELECT id,book_id,user_id,borrowed_at,due_at,returned_at,
                    datetime('now'),'approved','none',NULL,NULL,NULL,0
                    FROM loans"""
                )
            connection.execute("DROP TABLE loans")
            connection.execute("ALTER TABLE loans_v2 RENAME TO loans")

        add_column(connection, "users", "borrowing_limit", "INTEGER NOT NULL DEFAULT 5")
        add_column(connection, "users", "is_active", "INTEGER NOT NULL DEFAULT 1")
        add_column(connection, "books", "isbn", "TEXT NOT NULL DEFAULT ''")
        add_column(connection, "books", "publisher", "TEXT NOT NULL DEFAULT ''")
        add_column(connection, "books", "total_copies", "INTEGER NOT NULL DEFAULT 1")
        add_column(connection, "books", "available_copies", "INTEGER NOT NULL DEFAULT 1")
        add_column(connection, "books", "ebook_url", "TEXT NOT NULL DEFAULT ''")
        add_column(connection, "books", "popularity", "INTEGER NOT NULL DEFAULT 0")
        add_column(connection, "loans", "requested_at", "TEXT")
        add_column(connection, "loans", "request_status", "TEXT NOT NULL DEFAULT 'pending'")
        add_column(connection, "loans", "return_status", "TEXT NOT NULL DEFAULT 'none'")
        add_column(connection, "loans", "return_requested_at", "TEXT")
        add_column(connection, "loans", "approved_at", "TEXT")
        add_column(connection, "loans", "rejected_reason", "TEXT")
        add_column(connection, "loans", "fine", "REAL NOT NULL DEFAULT 0")
        add_column(connection, "notifications", "dedupe_key", "TEXT")
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_notifications_dedupe_key "
            "ON notifications(dedupe_key) WHERE dedupe_key IS NOT NULL"
        )

        bootstrap_password = os.getenv("LIBRARY_ADMIN_PASSWORD", "")
        bootstrap_email = os.getenv("LIBRARY_ADMIN_EMAIL", "admin@library.com").strip().lower()
        bootstrap_done = connection.execute(
            "SELECT value FROM security_settings WHERE name='admin_bootstrap_completed'"
        ).fetchone()
        if not bootstrap_done:
            if bootstrap_password:
                if len(bootstrap_password) < 16 or len(bootstrap_password) > 128:
                    raise ValueError("LIBRARY_ADMIN_PASSWORD must contain 16 to 128 characters")
                if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", bootstrap_email):
                    raise ValueError("LIBRARY_ADMIN_EMAIL must be a valid email address")
                admin = connection.execute(
                    "SELECT id,role FROM users WHERE email=?", (bootstrap_email,)
                ).fetchone()
                if admin and admin["role"] != "admin":
                    raise ValueError("LIBRARY_ADMIN_EMAIL belongs to a non-administrator account")
                if admin:
                    connection.execute(
                        "UPDATE users SET password_hash=?,is_active=1 WHERE id=?",
                        (hash_password(bootstrap_password), admin["id"]),
                    )
                else:
                    connection.execute(
                        """INSERT INTO users(full_name,email,password_hash,role,created_at)
                        VALUES(?,?,?,?,?)""",
                        ("Library Administrator", bootstrap_email,
                         hash_password(bootstrap_password), "admin", datetime.utcnow().isoformat()),
                    )
                connection.execute(
                    "UPDATE users SET is_active=0 WHERE role='admin' AND email<>?",
                    (bootstrap_email,),
                )
                connection.execute(
                    "INSERT INTO security_settings(name,value) VALUES('admin_bootstrap_completed','1')"
                )
            else:
                connection.execute("UPDATE users SET is_active=0 WHERE role='admin'")

        seed_catalog(connection)
        cover_by_book = {
            "B-001": "https://covers.openlibrary.org/b/isbn/9780525559474-L.jpg",
            "B-002": "https://covers.openlibrary.org/b/isbn/9780735211292-L.jpg",
            "B-003": "https://covers.openlibrary.org/b/isbn/9780593652886-L.jpg",
            "B-004": "https://covers.openlibrary.org/b/isbn/9780593321201-L.jpg",
        }
        for book_id, cover_url in cover_by_book.items():
            connection.execute(
                "UPDATE books SET cover_url=? WHERE book_id=?",
                (cover_url, book_id),
            )

        ensure_book_codes(connection)


def ensure_book_codes(connection):
    import qrcode
    from barcode import Code128
    from barcode.writer import ImageWriter

    code_dir = Path(__file__).parent / "web" / "codes"
    code_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.utcnow().isoformat()
    books = connection.execute("SELECT book_id,title FROM books").fetchall()
    for book in books:
        existing = connection.execute(
            "SELECT 1 FROM book_codes WHERE book_id=?", (book["book_id"],)
        ).fetchone()
        if existing:
            continue
        digest = hashlib.sha256(book["book_id"].encode("utf-8")).hexdigest()[:10].upper()
        barcode = f"OL{digest}"
        qr_payload = f"OLIVE-LIBRARY:{book['book_id']}"
        qr_path = code_dir / f"{book['book_id']}-qr.png"
        barcode_base = code_dir / f"{book['book_id']}-barcode"
        qrcode.make(qr_payload).save(qr_path)
        Code128(barcode, writer=ImageWriter()).save(str(barcode_base))
        connection.execute(
            """INSERT INTO book_codes(book_id,barcode,qr_payload,qr_image_url,barcode_image_url,created_at)
            VALUES(?,?,?,?,?,?)""",
            (book["book_id"], barcode, qr_payload,
             f"/static/codes/{qr_path.name}",
             f"/static/codes/{barcode_base.name}.png", now),
        )


def seed_catalog(connection):
    count = connection.execute("SELECT COUNT(*) FROM books").fetchone()[0]
    if count >= 200:
        return

    from seed_books import fetch_catalog
    records = fetch_catalog()
    now = datetime.utcnow().isoformat()
    for record in records:
        if record["isbn"]:
            existing = connection.execute(
                "SELECT book_id FROM books WHERE isbn=? OR "
                "(lower(title)=lower(?) AND lower(author)=lower(?))",
                (record["isbn"], record["title"], record["author"]),
            ).fetchone()
        else:
            existing = connection.execute(
                "SELECT book_id FROM books WHERE lower(title)=lower(?) AND lower(author)=lower(?)",
                (record["title"], record["author"]),
            ).fetchone()
        if existing:
            continue
        copies = record.get("copies", 3)
        connection.execute(
            """INSERT INTO books(
                book_id,title,author,status,category,description,publication_year,
                cover_url,added_at,isbn,publisher,total_copies,available_copies,
                ebook_url,popularity
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                record["book_id"], record["title"], record["author"], "available",
                record["category"], record["description"], record["publication_year"],
                record["cover_url"], now, record["isbn"], record["publisher"],
                copies, copies, record.get("ebook_url", ""), 0,
            ),
        )


def hash_password(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt.encode(), PASSWORD_ITERATIONS
    ).hex()
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt}${digest}"


def verify_password(password, password_hash):
    try:
        parts = password_hash.split("$")
        if len(parts) == 3:
            algorithm, salt, expected = parts
            iterations = LEGACY_PASSWORD_ITERATIONS
        elif len(parts) == 4:
            algorithm, rounds, salt, expected = parts
            iterations = int(rounds)
        else:
            return False
        if algorithm != "pbkdf2_sha256" or not 1 <= iterations <= 2_000_000:
            return False
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), salt.encode(), iterations
        ).hex()
        return secrets.compare_digest(actual, expected)
    except (ValueError, AttributeError):
        return False


def password_hash_needs_rehash(password_hash):
    try:
        parts = password_hash.split("$")
        return len(parts) != 4 or int(parts[1]) < PASSWORD_ITERATIONS
    except (ValueError, AttributeError):
        return True
