import os

from fastapi.testclient import TestClient

from database import get_connection
from main import app


client = TestClient(app)


def test_catalog_has_more_than_200_real_records():
    with get_connection() as connection:
        count = connection.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        missing_covers = connection.execute(
            "SELECT COUNT(*) FROM books WHERE cover_url='' AND book_id NOT LIKE 'TEST-%'"
        ).fetchone()[0]
    assert count >= 200
    assert missing_covers == 0


def test_registration_login_and_borrow_return_workflow():
    email = "workflow.student@example.com"
    client.post("/api/auth/register", json={
        "full_name": "Workflow Student",
        "email": email,
        "password": "Student2026!",
        "confirm_password": "Student2026!",
    })
    login = client.post("/api/auth/login", json={
        "email": email,
        "password": "Student2026!",
        "remember": False,
    })
    assert login.status_code == 200

    request = client.post("/api/loans/B-001/request")
    if request.status_code == 409:
        loans = client.get("/api/loans").json()
        loan = next((item for item in loans if item["book_id"] == "B-001"), None)
        assert loan is not None
    else:
        assert request.status_code == 200
        loan_id = request.json()["loan_id"]

        admin = TestClient(app)
        assert admin.post("/api/auth/login", json={
            "email": "admin@library.com",
            "password": os.environ["LIBRARY_ADMIN_PASSWORD"],
            "remember": False,
        }).status_code == 200
        assert admin.post(f"/api/loans/{loan_id}/approve").status_code == 200

        assert client.post(f"/api/loans/{loan_id}/return-request").status_code == 200
        assert admin.post(f"/api/loans/{loan_id}/return").status_code == 200

    with get_connection() as connection:
        copies = connection.execute(
            "SELECT available_copies,total_copies FROM books WHERE book_id='B-001'"
        ).fetchone()
    assert copies is not None
    assert 0 <= copies["available_copies"] <= copies["total_copies"]


def test_recommendation_preferences_and_similar_books():
    email = "recommendation.student@example.com"
    register = client.post("/api/auth/register", json={
        "full_name": "Recommendation Student",
        "email": email,
        "password": "Student2026!",
        "confirm_password": "Student2026!",
    })
    assert register.status_code in (200, 409)
    login = client.post("/api/auth/login", json={
        "email": email,
        "password": "Student2026!",
        "remember": False,
    })
    assert login.status_code == 200

    preference = client.put("/api/preferences", json={
        "favorite_categories": ["Artificial Intelligence", "Data Science"],
    })
    assert preference.status_code == 200
    assert "Artificial Intelligence" in preference.json()["favorite_categories"]

    personalized = client.get("/api/recommendations/personalized?limit=8")
    trending = client.get("/api/recommendations/trending?limit=8")
    similar = client.get("/api/recommendations/similar/B-001?limit=4")

    assert personalized.status_code == 200
    assert len(personalized.json()["items"]) > 0
    assert trending.status_code == 200
    assert len(trending.json()["items"]) > 0
    assert similar.status_code == 200
    assert len(similar.json()["items"]) > 0


def test_qr_issue_and_return_workflow():
    email = "qr.student@example.com"
    client.post("/api/auth/register", json={
        "full_name": "QR Student",
        "email": email,
        "password": "Student2026!",
        "confirm_password": "Student2026!",
    })
    student = TestClient(app)
    assert student.post("/api/auth/login", json={
        "email": email,
        "password": "Student2026!",
        "remember": False,
    }).status_code == 200

    admin = TestClient(app)
    assert admin.post("/api/auth/login", json={
        "email": "admin@library.com",
        "password": os.environ["LIBRARY_ADMIN_PASSWORD"],
        "remember": False,
    }).status_code == 200

    code = admin.get("/api/codes/B-002").json()
    assert code["qr_image_url"].endswith("-qr.png")
    assert code["barcode_image_url"].endswith("-barcode.png")

    before = admin.get("/api/scan/resolve", params={"code": code["qr_payload"]})
    assert before.status_code == 200
    available_before = before.json()["available_copies"]

    issued = admin.post("/api/scan/issue", json={
        "code": code["qr_payload"],
        "student_email": email,
    })
    assert issued.status_code == 200
    assert issued.json()["available_copies"] == available_before - 1
    with get_connection() as connection:
        issue_email = connection.execute(
            """SELECT COUNT(*) FROM email_outbox
            WHERE recipient=? AND event_key=?""",
            (email, f"loan:{issued.json()['loan_id']}:issued"),
        ).fetchone()[0]
    assert issue_email == 1

    duplicate_issue = admin.post("/api/scan/issue", json={
        "code": code["qr_payload"],
        "student_email": email,
    })
    assert duplicate_issue.status_code == 409

    returned = admin.post("/api/scan/return", json={"code": code["barcode"]})
    assert returned.status_code == 200
    assert returned.json()["available_copies"] == available_before
    with get_connection() as connection:
        return_email = connection.execute(
            """SELECT COUNT(*) FROM email_outbox
            WHERE recipient=? AND event_key=?""",
            (email, f"loan:{issued.json()['loan_id']}:returned"),
        ).fetchone()[0]
    assert return_email == 1

    duplicate_return = admin.post("/api/scan/return", json={"code": code["barcode"]})
    assert duplicate_return.status_code == 409
