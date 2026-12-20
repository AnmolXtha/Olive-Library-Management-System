import json
from datetime import datetime
from uuid import uuid4

from fastapi.testclient import TestClient

from database import get_connection, hash_password
from digital_library import available_gutenberg_formats, build_digital_book
from main import app


client = TestClient(app)


def test_gutenberg_import_requires_supported_formats_and_trusted_urls():
    record = {
        "id": 123,
        "title": "Public Domain Example",
        "copyright": False,
        "authors": [{"name": "Example Author"}],
        "subjects": ["History"],
        "summaries": ["A source-provided summary."],
        "formats": {
            "text/html; charset=utf-8": "https://www.gutenberg.org/ebooks/123.html.images",
            "application/epub+zip": "https://www.gutenberg.org/ebooks/123.epub.images",
            "application/pdf": "https://attacker.example/ebooks/123.pdf",
            "text/plain": "http://www.gutenberg.org/files/123/123-0.txt",
        },
    }

    formats = available_gutenberg_formats(record)
    assert formats == {
        "html": "https://www.gutenberg.org/ebooks/123.html.images",
        "epub": "https://www.gutenberg.org/ebooks/123.epub.images",
    }
    digital_book = build_digital_book(record)
    assert digital_book["rights_status"] == "public_domain_us"
    assert json.loads(digital_book["formats_json"]) == formats
    assert build_digital_book({**record, "formats": {"application/pdf": "https://evil.example/ebooks/123.pdf"}}) is None
    assert build_digital_book({**record, "copyright": True}) is None
    assert build_digital_book({**record, "copyright": None}) is None


def test_digital_catalog_and_reading_history_are_separate_and_user_scoped():
    suffix = uuid4().hex[:10]
    email = f"digital-{suffix}@example.com"
    now = datetime.utcnow().isoformat()
    formats = {
        "html": "https://www.gutenberg.org/ebooks/123.html.images",
        "pdf": "https://www.gutenberg.org/ebooks/123.pdf",
        "epub": "https://www.gutenberg.org/ebooks/123.epub.images",
    }
    with get_connection() as connection:
        physical_before = connection.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        user_cursor = connection.execute(
            """INSERT INTO users(full_name,email,password_hash,role,created_at)
            VALUES(?,?,?,?,?)""",
            (f"Digital Reader {suffix}", email, hash_password("TestPassword123!"), "student", now),
        )
        user_id = user_cursor.lastrowid
        book_cursor = connection.execute(
            """INSERT INTO digital_books(
                provider,provider_id,title,author,description,category,cover_url,provider_url,
                formats_json,publication_year,language,download_count,rights_status,
                metadata_source,synced_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("project_gutenberg", suffix, f"Digital Title {suffix}", "Digital Author",
             "A public-domain sample description.", "History",
             "https://covers.openlibrary.org/b/id/1-L.jpg",
             f"https://www.gutenberg.org/ebooks/{suffix}", json.dumps(formats), 1890,
             "en", 20, "public_domain_us", "Project Gutenberg + Open Library", now),
        )
        digital_book_id = book_cursor.lastrowid

    try:
        assert TestClient(app).get("/api/digital-books").status_code == 401
        assert client.post("/api/auth/login", json={
            "email": email, "password": "TestPassword123!", "remember": False,
        }).status_code == 200
        results = client.get("/api/digital-books", params={
            "search": f"Digital Title {suffix}", "category": "History",
        })
        assert results.status_code == 200
        item = results.json()["items"][0]
        assert item["id"] == digital_book_id
        assert item["read_format"] == "html"
        assert item["available_formats"] == ["epub", "html", "pdf"]
        assert item["rights_status"] == "public_domain_us"

        assert client.get("/api/digital-books/categories").json() == ["History"]
        assert client.get("/api/digital-books/my").json()["items"] == []

        read = client.get(
            f"/api/digital-books/{digital_book_id}/read?format=html",
            follow_redirects=False,
        )
        assert read.status_code == 302
        assert read.headers["location"] == formats["html"]
        assert client.get("/api/digital-books/my").json()["items"][0]["read_count"] == 1
        pdf_read = client.get(
            f"/api/digital-books/{digital_book_id}/read?format=pdf",
            follow_redirects=False,
        )
        assert pdf_read.status_code == 302
        assert pdf_read.headers["location"] == formats["pdf"]
        assert client.get("/api/digital-books/my").json()["items"][0]["read_count"] == 2

        epub = client.get(
            f"/api/digital-books/{digital_book_id}/download?format=epub",
            follow_redirects=False,
        )
        assert epub.status_code == 302
        assert epub.headers["location"] == formats["epub"]
        assert client.get(
            f"/api/digital-books/{digital_book_id}/download?format=doc",
            follow_redirects=False,
        ).status_code == 404

        with get_connection() as connection:
            assert connection.execute("SELECT COUNT(*) FROM books").fetchone()[0] == physical_before
    finally:
        with get_connection() as connection:
            connection.execute("DELETE FROM digital_reading_history WHERE user_id=?", (user_id,))
            connection.execute("DELETE FROM digital_books WHERE id=?", (digital_book_id,))
            connection.execute("DELETE FROM users WHERE id=?", (user_id,))
