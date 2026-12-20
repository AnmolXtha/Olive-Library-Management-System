from datetime import datetime, timedelta
from uuid import uuid4

import email_service
from api.library_api import notify_available_reservation
from database import get_connection
from email_service import create_notification, dispatch_email_outbox, generate_due_notifications
from fastapi.testclient import TestClient
from main import app


def test_email_outbox_and_notification_preferences(monkeypatch):
    email = f"mail-{uuid4().hex}@example.com"
    sent = []
    with get_connection() as connection:
        connection.execute(
            "INSERT INTO users(full_name,email,password_hash,role,created_at) VALUES(?,?,?,?,?)",
            ("Mail Test", email, "not-used", "student", datetime.utcnow().isoformat()),
        )
        user_id = connection.execute(
            "SELECT id FROM users WHERE email=?", (email,)
        ).fetchone()["id"]
        connection.execute(
            """INSERT INTO notification_preferences
            (user_id,email_enabled,updated_at) VALUES(?,0,?)""",
            (user_id, datetime.utcnow().isoformat()),
        )
        create_notification(
            connection, user_id, "Disabled email", "Still stored in-app",
            email_kind="issue_confirmation", dedupe_key=f"{email}:disabled",
        )
        assert connection.execute(
            "SELECT COUNT(*) FROM email_outbox WHERE recipient=?", (email,)
        ).fetchone()[0] == 0

        connection.execute(
            "UPDATE notification_preferences SET email_enabled=1 WHERE user_id=?",
            (user_id,),
        )
        create_notification(
            connection, user_id, "Issued", "Book due next week",
            email_kind="issue_confirmation", email_subject="Issue confirmation",
            dedupe_key=f"{email}:issued",
        )
        outbox = connection.execute(
            "SELECT id FROM email_outbox WHERE recipient=?", (email,)
        ).fetchone()
        assert outbox is not None

    monkeypatch.setenv("SMTP_HOST", "smtp.test.invalid")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_FROM", "library@example.com")
    monkeypatch.setenv("SMTP_STARTTLS", "true")
    monkeypatch.setattr(email_service, "send_message",
                        lambda config, recipient, subject, body: sent.append((recipient, subject, body)))
    result = dispatch_email_outbox(batch_size=1000)
    assert result["configured"] is True
    assert any(item[0] == email and item[1] == "Issue confirmation" for item in sent)

    with get_connection() as connection:
        status = connection.execute(
            "SELECT status FROM email_outbox WHERE recipient=? AND event_key=?",
            (email, f"{email}:issued"),
        ).fetchone()
        assert status["status"] == "sent"
        assert connection.execute(
            "SELECT COUNT(*) FROM notifications WHERE user_id=? AND is_read=0",
            (user_id,),
        ).fetchone()[0] == 2
        connection.execute("DELETE FROM email_outbox WHERE recipient=?", (email,))
        connection.execute("DELETE FROM notifications WHERE user_id=?", (user_id,))
        connection.execute("DELETE FROM notification_preferences WHERE user_id=?", (user_id,))
        connection.execute("DELETE FROM users WHERE id=?", (user_id,))


def test_due_overdue_and_reservation_notifications_are_deduplicated():
    email = f"alerts-{uuid4().hex}@example.com"
    now = datetime.utcnow()
    with get_connection() as connection:
        connection.execute(
            "INSERT INTO users(full_name,email,password_hash,role,created_at) VALUES(?,?,?,?,?)",
            ("Alert Test", email, "not-used", "student", now.isoformat()),
        )
        user_id = connection.execute(
            "SELECT id FROM users WHERE email=?", (email,)
        ).fetchone()["id"]
        books = connection.execute(
            "SELECT book_id,title FROM books ORDER BY book_id LIMIT 2"
        ).fetchall()
        loan_ids = []
        for book, due in zip(books, (now + timedelta(days=1), now - timedelta(days=3))):
            cursor = connection.execute(
                """INSERT INTO loans(book_id,user_id,borrowed_at,due_at,requested_at,
                request_status,return_status) VALUES(?,?,?,?,?,'approved','none')""",
                (book["book_id"], user_id, now.isoformat(), due.isoformat(), now.isoformat()),
            )
            loan_ids.append(cursor.lastrowid)

    assert generate_due_notifications() >= 2
    assert generate_due_notifications() >= 2

    with get_connection() as connection:
        items = connection.execute(
            "SELECT title,dedupe_key FROM notifications WHERE user_id=?", (user_id,)
        ).fetchall()
        assert {item["title"] for item in items} >= {"Book due soon", "Book overdue"}
        assert len(items) == 2

        reservation_book = books[0]
        connection.execute(
            """INSERT INTO reservations(book_id,user_id,status,created_at,expires_at)
            VALUES(?,?,'active',?,?)""",
            (reservation_book["book_id"], user_id, now.isoformat(),
             (now + timedelta(days=7)).isoformat()),
        )
        notify_available_reservation(connection, reservation_book["book_id"], reservation_book["title"])
        notify_available_reservation(connection, reservation_book["book_id"], reservation_book["title"])
        reservation_notice = connection.execute(
            "SELECT COUNT(*) FROM notifications WHERE user_id=? AND title='Reserved book available'",
            (user_id,),
        ).fetchone()[0]
        assert reservation_notice == 1
        queued_alerts = connection.execute(
            "SELECT COUNT(*) FROM email_outbox WHERE recipient=?", (email,)
        ).fetchone()[0]
        assert queued_alerts == 3

        connection.execute("DELETE FROM email_outbox WHERE recipient=?", (email,))
        connection.execute("DELETE FROM notifications WHERE user_id=?", (user_id,))
        connection.execute("DELETE FROM reservations WHERE user_id=?", (user_id,))
        connection.execute("DELETE FROM loans WHERE user_id=?", (user_id,))
        connection.execute("DELETE FROM notification_preferences WHERE user_id=?", (user_id,))
        connection.execute("DELETE FROM users WHERE id=?", (user_id,))


def test_notification_history_and_preferences_are_user_scoped():
    email = f"history-{uuid4().hex}@example.com"
    client = TestClient(app)
    assert client.post("/api/auth/register", json={
        "full_name": "History Test",
        "email": email,
        "password": "Student2026!",
        "confirm_password": "Student2026!",
    }).status_code == 200
    assert client.post("/api/auth/login", json={
        "email": email,
        "password": "Student2026!",
        "remember": False,
    }).status_code == 200

    preferences = client.put("/api/notification-preferences", json={
        "email_enabled": False,
        "issue_confirmation": True,
        "return_confirmation": True,
        "due_reminders": False,
        "overdue_alerts": True,
        "reservation_alerts": True,
    })
    assert preferences.status_code == 200
    assert client.get("/api/notification-preferences").json()["email_enabled"] is False

    with get_connection() as connection:
        user_id = connection.execute(
            "SELECT id FROM users WHERE email=?", (email,)
        ).fetchone()["id"]
        create_notification(connection, user_id, "History item", "Private notification")

    history = client.get("/api/notifications/center")
    assert history.status_code == 200
    assert history.json()["unread_count"] == 1
    notification_id = history.json()["items"][0]["id"]
    assert client.post(f"/api/notifications/{notification_id}/read").status_code == 200
    assert client.get("/api/notifications/center").json()["unread_count"] == 0

    with get_connection() as connection:
        connection.execute("DELETE FROM notifications WHERE user_id=?", (user_id,))
        connection.execute("DELETE FROM notification_preferences WHERE user_id=?", (user_id,))
        connection.execute("DELETE FROM users WHERE id=?", (user_id,))
