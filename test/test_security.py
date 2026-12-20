import hashlib
import os
import re
import sqlite3
from datetime import datetime, timedelta
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

import api.library_api as library_api
import database
from backup_database import create_database_backup
from database import get_connection, hash_password, verify_password
from main import app


ADMIN_PASSWORD = os.environ["LIBRARY_ADMIN_PASSWORD"]


def insert_student(email, password="StudentSecurityPass-2026!"):
    now = datetime.utcnow().isoformat()
    with get_connection() as connection:
        cursor = connection.execute(
            """INSERT INTO users(full_name,email,password_hash,role,created_at)
            VALUES(?,?,?,?,?)""",
            ("Security Test Student", email, hash_password(password), "student", now),
        )
    return cursor.lastrowid


def login(client, email="admin@library.com", password=ADMIN_PASSWORD):
    return client.post("/api/auth/login", json={
        "email": email, "password": password, "remember": False,
    })


def test_login_is_rate_limited_and_returns_generic_errors():
    email = f"throttle-{uuid4().hex}@example.com"
    password = "StudentSecurityPass-2026!"
    user_id = insert_student(email, password)
    client = TestClient(app, client=("192.0.2.44", 4567))
    try:
        for _ in range(4):
            response = login(client, email, "WrongPassword-2026!")
            assert response.status_code == 401
            assert response.json()["detail"] == "Invalid email or password"
        assert login(client, email, "WrongPassword-2026!").status_code == 429
        assert login(client, email, password).status_code == 429
    finally:
        with get_connection() as connection:
            connection.execute("DELETE FROM users WHERE id=?", (user_id,))
            connection.execute("DELETE FROM login_attempts")


def test_sessions_expire_and_deactivated_students_are_revoked(tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARY_BACKUP_DIR", str(tmp_path))
    email = f"session-{uuid4().hex}@example.com"
    user_id = insert_student(email)
    student = TestClient(app)
    admin = TestClient(app)
    try:
        assert login(student, email, "StudentSecurityPass-2026!").status_code == 200
        session_token = student.cookies.get("library_session")
        session_hash = hashlib.sha256(session_token.encode()).hexdigest()
        with get_connection() as connection:
            connection.execute(
                "UPDATE auth_sessions SET expires_at=? WHERE session_hash=?",
                ((datetime.utcnow() - timedelta(seconds=1)).isoformat(), session_hash),
            )
        assert student.get("/api/auth/me").status_code == 401

        assert login(student, email, "StudentSecurityPass-2026!").status_code == 200
        assert student.get("/api/users").status_code == 403
        assert student.post("/api/admin/backup").status_code == 403
        assert login(admin).status_code == 200
        assert admin.patch(f"/api/users/{user_id}?is_active=false").status_code == 200
        assert student.get("/api/auth/me").status_code == 401
        assert admin.post("/api/admin/backup").status_code == 200
    finally:
        with get_connection() as connection:
            connection.execute("DELETE FROM activity_logs WHERE details LIKE ?", (f"%#{user_id}%",))
            connection.execute("DELETE FROM users WHERE id=?", (user_id,))


def test_csrf_requires_same_origin_and_matching_double_submit_token():
    client = TestClient(app)
    assert client.post(
        "/api/auth/logout", headers={"Origin": "https://attacker.example"}
    ).status_code == 403
    assert client.post(
        "/api/auth/logout", headers={"Origin": "http://testserver"}
    ).status_code == 403

    response = client.get("/")
    assert response.status_code == 200
    token = client.cookies.get("library_csrf")
    assert token
    assert client.post(
        "/api/auth/logout",
        headers={"Origin": "http://testserver", "X-CSRF-Token": token},
    ).status_code == 200


def test_password_reset_is_single_use_and_revokes_existing_sessions():
    email = f"reset-{uuid4().hex}@example.com"
    old_password = "OldStudentPassword-2026!"
    new_password = "NewStudentPassword-2026!"
    user_id = insert_student(email, old_password)
    client = TestClient(app)
    try:
        assert login(client, email, old_password).status_code == 200
        request = client.post("/api/auth/password-reset/request", json={"email": email})
        assert request.status_code == 200
        assert email not in request.text
        unknown = client.post(
            "/api/auth/password-reset/request",
            json={"email": f"missing-{uuid4().hex}@example.com"},
        )
        assert unknown.json() == request.json()
        with get_connection() as connection:
            message = connection.execute(
                """SELECT body FROM email_outbox
                WHERE recipient=? AND subject='Reset your library password'
                ORDER BY id DESC LIMIT 1""",
                (email,),
            ).fetchone()["body"]
        token = re.search(r"reset_token=([A-Za-z0-9_-]+)", message).group(1)

        completed = client.post("/api/auth/password-reset/confirm", json={
            "token": token,
            "password": new_password,
            "confirm_password": new_password,
        })
        assert completed.status_code == 200
        assert client.get("/api/auth/me").status_code == 401
        assert client.post("/api/auth/password-reset/confirm", json={
            "token": token,
            "password": new_password,
            "confirm_password": new_password,
        }).status_code == 400
        with get_connection() as connection:
            assert connection.execute(
                "SELECT 1 FROM email_outbox WHERE recipient=?", (email,)
            ).fetchone() is None
        assert login(client, email, old_password).status_code == 401
        assert login(client, email, new_password).status_code == 200
    finally:
        with get_connection() as connection:
            connection.execute("DELETE FROM email_outbox WHERE recipient=?", (email,))
            connection.execute("DELETE FROM users WHERE id=?", (user_id,))
            connection.execute("DELETE FROM login_attempts")


def test_cover_upload_rejects_non_images_and_reencodes_valid_images(monkeypatch, tmp_path):
    monkeypatch.setattr(library_api, "UPLOAD_DIR", tmp_path)
    with get_connection() as connection:
        original_cover = connection.execute(
            "SELECT cover_url FROM books WHERE book_id='B-001'"
        ).fetchone()["cover_url"]
    admin = TestClient(app)
    assert login(admin).status_code == 200
    invalid = admin.post(
        "/api/books/B-001/cover",
        files={"file": ("fake.png", b"<script>alert(1)</script>", "image/png")},
    )
    assert invalid.status_code == 400
    assert list(tmp_path.iterdir()) == []
    oversized = admin.post(
        "/api/books/B-001/cover",
        files={"file": ("large.png", b"x" * (library_api.MAX_COVER_BYTES + 1), "image/png")},
    )
    assert oversized.status_code == 413
    assert list(tmp_path.iterdir()) == []

    image = Image.new("RGB", (4, 4), "green")
    image_data = BytesIO()
    image.save(image_data, format="PNG")
    try:
        uploaded = admin.post(
            "/api/books/B-001/cover",
            files={"file": ("cover.png", image_data.getvalue(), "image/png")},
        )
        assert uploaded.status_code == 200
        destination = tmp_path / uploaded.json()["cover_url"].rsplit("/", 1)[-1]
        with Image.open(destination) as checked:
            assert checked.format == "PNG"
            assert checked.size == (4, 4)
        destination.unlink()
    finally:
        with get_connection() as connection:
            connection.execute(
                "UPDATE books SET cover_url=? WHERE book_id='B-001'", (original_cover,)
            )


def test_book_links_reject_script_urls():
    with pytest.raises(ValidationError):
        library_api.BookRequest(
            book_id="XSS-1",
            title="Safe title",
            ebook_url="javascript:alert(1)",
        )


def test_catalog_search_treats_sql_syntax_as_data():
    response = TestClient(app).get(
        "/api/books", params={"search": "' OR 1=1 --"}
    )
    assert response.status_code == 200
    assert response.json()["total"] == 0
    with get_connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM users").fetchone()[0] >= 1


def test_database_backup_is_valid_and_not_public(tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARY_BACKUP_DIR", str(tmp_path))
    backup = create_database_backup()
    assert backup.parent == tmp_path.resolve()
    with sqlite3.connect(backup) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    admin = TestClient(app)
    assert login(admin).status_code == 200
    response = admin.post("/api/admin/backup")
    assert response.status_code == 200
    assert (tmp_path / response.json()["filename"]).is_file()
    assert admin.get(f"/static/{response.json()['filename']}").status_code == 404


def test_password_hashes_use_new_work_factor_and_keep_legacy_verification():
    current_hash = hash_password("StrongTestPassword-2026!")
    assert current_hash.split("$")[1] == "600000"
    assert verify_password("StrongTestPassword-2026!", current_hash)
    legacy_salt = "legacy-test-salt"
    legacy_digest = hashlib.pbkdf2_hmac(
        "sha256", b"LegacyPassword-2026!", legacy_salt.encode(), 120_000
    ).hex()
    assert verify_password(
        "LegacyPassword-2026!", f"pbkdf2_sha256${legacy_salt}${legacy_digest}"
    )
    assert database.password_hash_needs_rehash(
        f"pbkdf2_sha256${legacy_salt}${legacy_digest}"
    )


def test_authentication_cookies_and_response_headers_are_hardened(monkeypatch):
    monkeypatch.setattr(library_api, "COOKIE_SECURE", True)
    client = TestClient(app)
    response = login(client)
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "secure" in cookie
    assert "samesite=lax" in cookie
    page = client.get("/")
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    docs = client.get("/docs")
    assert docs.status_code == 200
    assert "requestInterceptor" in docs.text
    assert "X-CSRF-Token" in docs.text
    assert "'unsafe-inline'" in docs.headers["content-security-policy"]


def test_fresh_database_does_not_create_default_admin(monkeypatch, tmp_path):
    fresh_path = tmp_path / "fresh-library.sqlite3"
    monkeypatch.setattr(database, "DB_PATH", fresh_path)
    monkeypatch.delenv("LIBRARY_ADMIN_PASSWORD", raising=False)
    database.initialize_database()
    with get_connection() as connection:
        admins = connection.execute(
            "SELECT COUNT(*) FROM users WHERE role='admin'"
        ).fetchone()[0]
    assert admins == 0
