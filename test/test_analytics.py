import os
from datetime import datetime
from io import BytesIO
from uuid import uuid4

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from database import get_connection, hash_password
from main import app


client = TestClient(app)


def test_admin_analytics_filters_and_exports_live_database_records():
    suffix = uuid4().hex[:10]
    email = f"analytics-{suffix}@example.com"
    book_id = f"ANALYTICS-{suffix}"
    now = datetime.utcnow().isoformat()
    with get_connection() as connection:
        cursor = connection.execute(
            """INSERT INTO users(full_name,email,password_hash,role,created_at)
            VALUES(?,?,?,?,?)""",
            (f"Analytics Student {suffix}", email, hash_password("TestPassword123!"), "student", now),
        )
        student_id = cursor.lastrowid
        connection.execute(
            """INSERT INTO books(book_id,title,author,status,category,added_at,total_copies,available_copies)
            VALUES(?,?,?,?,?,?,?,?)""",
            (book_id, f"Analytics Book {suffix}", "Test Author", "available",
             f"Analytics Category {suffix}", now, 3, 2),
        )
        connection.executemany(
            """INSERT INTO loans(book_id,user_id,borrowed_at,due_at,returned_at,requested_at,
            request_status,return_status,fine) VALUES(?,?,?,?,?,?,?,?,?)""",
            [
                (book_id, student_id, "2026-01-03T10:00:00", "2026-01-17T10:00:00",
                 "2026-02-15T10:00:00", "2026-01-03T10:00:00", "approved", "approved", 6.0),
                (book_id, student_id, "2026-01-20T10:00:00", "2026-02-01T10:00:00",
                 None, "2026-01-20T10:00:00", "approved", "none", 0.0),
            ],
        )

    try:
        assert TestClient(app).get("/api/admin/analytics").status_code == 401
        login = client.post("/api/auth/login", json={
            "email": "admin@library.com",
            "password": os.environ["LIBRARY_ADMIN_PASSWORD"],
            "remember": False,
        })
        assert login.status_code == 200
        response = client.get(
            "/api/admin/analytics",
            params={"start_date": "2026-01-01", "end_date": "2026-02-28"},
        )
        assert response.status_code == 200
        report = response.json()
        assert report["summary"]["total_books"] >= 1
        assert report["summary"]["issued_books"] >= 1
        assert any(row["email"] == email for row in report["most_active_students"])
        assert [row["month"] for row in report["monthly_statistics"]] == ["2026-01", "2026-02"]
        assert report["monthly_statistics"][0]["borrowed"] == 2
        assert report["monthly_statistics"][1]["returned"] == 1
        assert report["fine_statistics"]["total_collected"] >= 6
        assert any(row["book_id"] == book_id for row in report["overdue_books"])
        assert any(row["category"] == f"Analytics Category {suffix}"
                   for row in report["category_statistics"])

        excel = client.get(
            "/api/admin/analytics/export.xlsx",
            params={"start_date": "2026-01-01", "end_date": "2026-02-28"},
        )
        assert excel.status_code == 200
        assert excel.headers["content-type"].startswith(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        assert excel.content.startswith(b"PK")
        workbook = load_workbook(BytesIO(excel.content), read_only=True, data_only=True)
        assert {"Overview", "Monthly", "Most borrowed", "Active students", "Overdue", "Categories"} <= set(workbook.sheetnames)
        assert list(workbook["Monthly"].iter_rows(values_only=True))[2][2] == 1

        pdf = client.get(
            "/api/admin/analytics/export.pdf",
            params={"start_date": "2026-01-01", "end_date": "2026-02-28"},
        )
        assert pdf.status_code == 200
        assert pdf.headers["content-type"] == "application/pdf"
        assert pdf.content.startswith(b"%PDF")

        assert client.get("/api/admin/analytics", params={
            "start_date": "2026-02-28", "end_date": "2026-01-01"
        }).status_code == 400
        assert client.get("/api/admin/analytics", params={
            "start_date": "20260101", "end_date": "2026-02-28"
        }).status_code == 400
    finally:
        with get_connection() as connection:
            connection.execute("DELETE FROM loans WHERE book_id=?", (book_id,))
            connection.execute("DELETE FROM books WHERE book_id=?", (book_id,))
            connection.execute("DELETE FROM users WHERE id=?", (student_id,))
