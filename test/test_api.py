import os

from fastapi.testclient import TestClient
from main import app
from uuid import uuid4

client = TestClient(app)

def admin_login():
    return client.post("/api/auth/login", json={
        "email": "admin@library.com",
        "password": os.environ["LIBRARY_ADMIN_PASSWORD"],
        "remember": False,
    })

def test_create_book():
    admin_login()
    book_id = f"TEST-B1-{uuid4().hex[:8]}"
    response = client.post("/api/books", json={
        "book_id": book_id, "title": f"Test Book {uuid4().hex[:6]}", "author": "Test Author",
        "category": "Education", "total_copies": 2,
    })
    assert response.status_code == 200
    assert response.json()["book_id"] == book_id

def test_get_books():
    admin_login()
    client.post("/api/books", json={
        "book_id": f"TEST-B2-{uuid4().hex[:8]}",
        "title": f"Another Book {uuid4().hex[:6]}",
        "total_copies": 1,
    })
    response = client.get("/api/books")
    assert response.status_code == 200
    assert response.json()["total"] >= 1

def test_update_book():
    admin_login()
    book_id = f"TEST-B3-{uuid4().hex[:8]}"
    client.post("/api/books", json={"book_id": book_id, "title": f"Old Title {uuid4().hex[:6]}", "total_copies": 1})
    response = client.put(f"/api/books/{book_id}", json={
        "book_id": book_id, "title": f"New Title {uuid4().hex[:6]}", "author": "Unknown",
        "category": "General", "total_copies": 1,
    })
    assert response.status_code == 200
    assert response.json()["title"].startswith("New Title")

def test_checkout_book():
    admin_login()
    book_id = f"TEST-B4-{uuid4().hex[:8]}"
    client.post("/api/books", json={"book_id": book_id, "title": f"Checkout Me {uuid4().hex[:6]}", "total_copies": 1})
    response = client.post(f"/api/loans/{book_id}/request")
    assert response.status_code == 200
    assert "loan_id" in response.json()

def test_dashboard_prioritizes_books_with_covers():
    admin_login()
    client.post("/api/books", json={
        "book_id": f"TEST-DASHBOARD-{uuid4().hex[:8]}",
        "title": "Book without a cover",
        "total_copies": 1,
    })

    response = client.get("/api/dashboard")

    assert response.status_code == 200
    assert len(response.json()["recent"]) == 8
    assert all(book["cover_url"] for book in response.json()["recent"])
