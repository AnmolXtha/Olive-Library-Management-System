from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient  # type: ignore[import-not-found]

from database import get_connection, hash_password
from main import app


def test_chatbot_requires_login_and_rejects_blank_messages():
    client = TestClient(app)
    assert client.post("/api/chatbot", json={"message": "Find a book"}).status_code == 401

    email = f"chatbot-{uuid4().hex}@example.com"
    try:
        assert client.post("/api/auth/register", json={
            "full_name": "Chatbot Student",
            "email": email,
            "password": "Student2026!",
            "confirm_password": "Student2026!",
        }).status_code == 200
        assert client.post("/api/auth/login", json={
            "email": email, "password": "Student2026!", "remember": False,
        }).status_code == 200
        assert client.post("/api/chatbot", json={"message": "  "}).status_code == 422
    finally:
        with get_connection() as connection:
            connection.execute("DELETE FROM users WHERE email=?", (email,))


def test_chatbot_uses_catalog_and_only_returns_the_signed_in_users_loans():
    suffix = uuid4().hex[:10]
    now = datetime.utcnow().isoformat()
    due_at = (datetime.utcnow() + timedelta(days=5)).isoformat()
    emails = [f"chatbot-{suffix}-{index}@example.com" for index in range(2)]
    book_ids = [f"CHAT-{suffix}-{index}" for index in range(2)]
    titles = [f"Chatbot Visible {suffix}", f"Private Loan Title {suffix}"]
    with get_connection() as connection:
        user_ids = []
        for index, email in enumerate(emails):
            cursor = connection.execute(
                """INSERT INTO users(full_name,email,password_hash,role,created_at)
                VALUES(?,?,?,?,?)""",
                (f"Chatbot Student {index}", email, hash_password("Student2026!"),
                 "student", now),
            )
            user_ids.append(cursor.lastrowid)
        for index, (book_id, title, user_id) in enumerate(zip(book_ids, titles, user_ids)):
            connection.execute(
                """INSERT INTO books(
                    book_id,title,author,status,category,description,publication_year,
                    isbn,publisher,added_at,total_copies,available_copies
                ) VALUES(?,?,?,'available','History',?,2024,'9781234567890','Library Press',?,2,2)""",
                (book_id, title, "Library Author", f"Description for {title}", now),
            )
            if index == 0:
                connection.execute(
                    """INSERT INTO loans(
                        book_id,user_id,borrowed_at,due_at,requested_at,request_status,return_status
                    ) VALUES(?,?,?,?,?,'approved','none')""",
                    (book_id, user_id, now, due_at, now),
                )
            else:
                connection.execute(
                    """INSERT INTO loans(book_id,user_id,requested_at,request_status,return_status)
                    VALUES(?,?,?,'pending','none')""",
                    (book_id, user_id, now),
                )

    client = TestClient(app)
    try:
        login = client.post("/api/auth/login", json={
            "email": emails[0], "password": "Student2026!", "remember": False,
        })
        assert login.status_code == 200

        answer = client.post("/api/chatbot", json={"message": "What is my borrowing status?"})
        assert answer.status_code == 200
        loans = answer.json()["loans"]
        assert len(loans) == 1
        assert loans[0]["title"] == titles[0]

        due = client.post("/api/chatbot", json={"message": "When is my due date?"})
        assert due.status_code == 200
        assert due.json()["loans"][0]["due_at"] == due_at
        expected_days = (datetime.fromisoformat(due_at).date() - datetime.utcnow().date()).days
        assert due.json()["loans"][0]["remaining_days"] == expected_days

        search = client.post("/api/chatbot", json={"message": "Tell me about Chatbot Visible"})
        assert search.status_code == 200
        book = search.json()["books"][0]
        assert book["title"] == titles[0]
        assert book["author"] == "Library Author"
        assert book["description"] == f"Description for {titles[0]}"
        assert book["publication_year"] == 2024
        assert book["isbn"] == "9781234567890"
        assert book["publisher"] == "Library Press"

        missing_book = client.post("/api/chatbot", json={
            "message": "Tell me about The Mystery Book",
        })
        assert "couldn't find a matching book" in missing_book.json()["message"]

        categories = client.post("/api/chatbot", json={"message": "What book categories are there?"})
        assert categories.status_code == 200
        assert categories.json()["categories"]

        rules = client.post("/api/chatbot", json={"message": "How many books can I borrow?"})
        assert rules.status_code == 200
        assert "borrowing limit" in rules.json()["message"]
    finally:
        with get_connection() as connection:
            connection.executemany("DELETE FROM loans WHERE book_id=?", [(book_id,) for book_id in book_ids])
            connection.executemany("DELETE FROM books WHERE book_id=?", [(book_id,) for book_id in book_ids])
            connection.execute("DELETE FROM users WHERE id IN (?,?)", user_ids)
