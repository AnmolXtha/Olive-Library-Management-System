import os
import re
import secrets
import hashlib
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import uuid4

from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from PIL import Image, UnidentifiedImageError
import qrcode
from barcode import Code128
from barcode.writer import ImageWriter
from openpyxl import Workbook
from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from database import (
    get_connection,
    hash_password,
    password_hash_needs_rehash,
    verify_password,
)
from digital_library import public_digital_book, resolve_digital_format
from email_service import create_notification
from assistant_service import answer_library_question


router = APIRouter(prefix="/api", tags=["Library"])
UPLOAD_DIR = Path(__file__).parent.parent / "web" / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
CODE_DIR = Path(__file__).parent.parent / "web" / "codes"
CODE_DIR.mkdir(parents=True, exist_ok=True)
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "true").strip().lower() == "true"
SESSION_COOKIE = "library_session"
LOGIN_WINDOW = timedelta(minutes=15)
LOGIN_LOCKOUT = timedelta(minutes=15)
LOGIN_MAX_ATTEMPTS = 5
MAX_COVER_BYTES = 5 * 1024 * 1024
MAX_COVER_PIXELS = 20_000_000
_dummy_password_hash = None


class RegisterRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=100)
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=12, max_length=128)
    confirm_password: str = Field(max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)
    remember: bool = False


class PasswordResetRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class PasswordResetCompleteRequest(BaseModel):
    token: str = Field(min_length=20, max_length=128)
    password: str = Field(min_length=12, max_length=128)
    confirm_password: str = Field(max_length=128)


class BookRequest(BaseModel):
    book_id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=250)
    author: str = Field(default="Unknown", max_length=200)
    category: str = Field(default="General", max_length=100)
    description: str = Field(default="", max_length=5000)
    isbn: str = Field(default="", max_length=32)
    publisher: str = Field(default="", max_length=200)
    cover_url: str = Field(default="", max_length=2048)
    ebook_url: str = Field(default="", max_length=2048)
    total_copies: int = Field(default=1, ge=1, le=100_000)
    publication_year: int | None = Field(default=None, ge=0, le=2100)

    @field_validator("cover_url", "ebook_url")
    @classmethod
    def validate_public_resource_url(cls, value):
        if not value:
            return value
        if value.startswith("/static/") and not value.startswith("//"):
            return value
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or parsed.username
            or parsed.password
        ):
            raise ValueError("Book image and eBook links must use HTTPS or a local static path")
        return value


class ReviewRequest(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=2000)


class PreferencesRequest(BaseModel):
    favorite_categories: list[str] = Field(default_factory=list, max_length=10)


class ScanIssueRequest(BaseModel):
    code: str = Field(min_length=1, max_length=200)
    student_email: str = Field(min_length=3, max_length=254)


class ScanReturnRequest(BaseModel):
    code: str = Field(min_length=1, max_length=200)


class NotificationPreferencesRequest(BaseModel):
    email_enabled: bool = True
    issue_confirmation: bool = True
    return_confirmation: bool = True
    due_reminders: bool = True
    overdue_alerts: bool = True
    reservation_alerts: bool = True


class ChatbotRequest(BaseModel):
    message: str = Field(min_length=1, max_length=500)


def valid_email(email):
    return re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email or "") is not None


def _login_attempt_keys(email, client_ip):
    values = (f"account-ip:{email}:{client_ip}", f"ip:{client_ip}")
    return [hashlib.sha256(value.encode("utf-8")).hexdigest() for value in values]


def _login_locked(connection, keys, now):
    placeholders = ",".join("?" for _ in keys)
    rows = connection.execute(
        f"SELECT locked_until FROM login_attempts WHERE attempt_key IN ({placeholders})",
        keys,
    ).fetchall()
    return any(row["locked_until"] and row["locked_until"] > now.isoformat() for row in rows)


def _record_login_failure(keys, now):
    window_start = (now - LOGIN_WINDOW).isoformat()
    lock_until = (now + LOGIN_LOCKOUT).isoformat()
    locked = False
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for key in keys:
            row = connection.execute(
                "SELECT attempts,window_started_at FROM login_attempts WHERE attempt_key=?",
                (key,),
            ).fetchone()
            if not row or row["window_started_at"] < window_start:
                attempts = 1
                started_at = now.isoformat()
            else:
                attempts = row["attempts"] + 1
                started_at = row["window_started_at"]
            blocked_until = lock_until if attempts >= LOGIN_MAX_ATTEMPTS else None
            connection.execute(
                """INSERT INTO login_attempts(attempt_key,attempts,window_started_at,locked_until)
                VALUES(?,?,?,?) ON CONFLICT(attempt_key) DO UPDATE SET
                attempts=excluded.attempts,window_started_at=excluded.window_started_at,
                locked_until=excluded.locked_until""",
                (key, attempts, started_at, blocked_until),
            )
            locked = locked or blocked_until is not None
    return locked


def _dummy_hash():
    global _dummy_password_hash
    if _dummy_password_hash is None:
        _dummy_password_hash = hash_password(secrets.token_urlsafe(32))
    return _dummy_password_hash


def session_user(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if not token or len(token) > 128:
        raise HTTPException(status_code=401, detail="Please log in")
    session_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = datetime.utcnow().isoformat()
    session = None
    with get_connection() as connection:
        row = connection.execute(
            """SELECT users.* FROM auth_sessions
            JOIN users ON users.id=auth_sessions.user_id
            WHERE auth_sessions.session_hash=? AND auth_sessions.expires_at>?""",
            (session_hash, now),
        ).fetchone()
        if not row or not row["is_active"] or row["role"] not in {"admin", "student"}:
            connection.execute("DELETE FROM auth_sessions WHERE session_hash=?", (session_hash,))
        else:
            session = user_row(row)
            connection.execute("DELETE FROM auth_sessions WHERE expires_at<=?", (now,))
    if not session:
        raise HTTPException(status_code=401, detail="Please log in")
    return session


def require_admin(request: Request):
    user = session_user(request)
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Administrator access required")
    return user


def user_row(row):
    return {
        "id": row["id"], "full_name": row["full_name"], "email": row["email"],
        "role": row["role"], "created_at": row["created_at"],
        "borrowing_limit": row["borrowing_limit"],
    }


def ensure_one_book_code(connection, book_id):
    existing = connection.execute(
        "SELECT * FROM book_codes WHERE book_id=?", (book_id,)
    ).fetchone()
    if existing:
        return dict(existing)
    digest = hashlib.sha256(book_id.encode("utf-8")).hexdigest()[:10].upper()
    barcode = f"OL{digest}"
    qr_payload = f"OLIVE-LIBRARY:{book_id}"
    qr_path = CODE_DIR / f"{book_id}-qr.png"
    barcode_base = CODE_DIR / f"{book_id}-barcode"
    qrcode.make(qr_payload).save(qr_path)
    Code128(barcode, writer=ImageWriter()).save(str(barcode_base))
    now = datetime.utcnow().isoformat()
    connection.execute(
        """INSERT INTO book_codes(book_id,barcode,qr_payload,qr_image_url,barcode_image_url,created_at)
        VALUES(?,?,?,?,?,?)""",
        (book_id, barcode, qr_payload,
         f"/static/codes/{qr_path.name}",
         f"/static/codes/{barcode_base.name}.png", now),
    )
    return connection.execute(
        "SELECT * FROM book_codes WHERE book_id=?", (book_id,)
    ).fetchone()


def resolve_scanned_code(connection, code):
    normalized = code.strip()
    row = connection.execute(
        """SELECT book_codes.*,books.title,books.author,books.category,books.available_copies,
        books.total_copies,books.cover_url
        FROM book_codes JOIN books ON books.book_id=book_codes.book_id
        WHERE book_codes.qr_payload=? OR book_codes.barcode=?""",
        (normalized, normalized),
    ).fetchone()
    if not row and normalized.startswith("OLIVE-LIBRARY:"):
        book_id = normalized.split(":", 1)[1].strip()
        row = connection.execute(
            """SELECT book_codes.*,books.title,books.author,books.category,books.available_copies,
            books.total_copies,books.cover_url
            FROM book_codes JOIN books ON books.book_id=book_codes.book_id
            WHERE book_codes.book_id=?""",
            (book_id,),
        ).fetchone()
    return row


@router.get("/codes/{book_id}")
def get_book_codes(book_id: str, request: Request):
    require_admin(request)
    with get_connection() as connection:
        if connection.execute("SELECT 1 FROM books WHERE book_id=?", (book_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail="Book not found")
        code = ensure_one_book_code(connection, book_id)
    return dict(code)


@router.get("/scan/resolve")
def resolve_scan(code: str, request: Request):
    require_admin(request)
    with get_connection() as connection:
        row = resolve_scanned_code(connection, code)
    if not row:
        raise HTTPException(status_code=404, detail="Scanned book code not found")
    return dict(row)


@router.post("/scan/issue")
def issue_from_scan(payload: ScanIssueRequest, request: Request):
    admin = require_admin(request)
    if not valid_email(payload.student_email):
        raise HTTPException(status_code=400, detail="Enter a valid student email")
    now = datetime.utcnow()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        scanned = resolve_scanned_code(connection, payload.code)
        if not scanned:
            raise HTTPException(status_code=404, detail="Scanned book code not found")
        student = connection.execute(
            "SELECT * FROM users WHERE email=? AND role='student' AND is_active=1",
            (payload.student_email.lower(),),
        ).fetchone()
        if not student:
            raise HTTPException(status_code=404, detail="Authorized student account not found")
        book = connection.execute(
            "SELECT * FROM books WHERE book_id=?", (scanned["book_id"],)
        ).fetchone()
        if book["available_copies"] <= 0:
            raise HTTPException(status_code=409, detail="No copies are available")
        duplicate = connection.execute(
            """SELECT id FROM loans WHERE book_id=? AND user_id=? AND
            request_status='approved' AND return_status!='approved'""",
            (scanned["book_id"], student["id"]),
        ).fetchone()
        if duplicate:
            raise HTTPException(status_code=409, detail="This student already has an active issue for this book")
        active = connection.execute(
            """SELECT COUNT(*) FROM loans WHERE user_id=? AND request_status='approved'
            AND return_status!='approved'""",
            (student["id"],),
        ).fetchone()[0]
        if active >= student["borrowing_limit"]:
            raise HTTPException(status_code=409, detail="Student borrowing limit reached")
        due = now + timedelta(days=14)
        cursor = connection.execute(
            """INSERT INTO loans(book_id,user_id,borrowed_at,due_at,requested_at,request_status,
            return_status,approved_at) VALUES(?,?,?,?,?,?,?,?)""",
            (scanned["book_id"], student["id"], now.isoformat(), due.isoformat(), now.isoformat(),
             "approved", "none", now.isoformat()),
        )
        available = book["available_copies"] - 1
        connection.execute(
            "UPDATE books SET available_copies=?,status=? WHERE book_id=?",
            (available, "available" if available else "issued", scanned["book_id"]),
        )
        connection.execute("UPDATE books SET popularity=popularity+1 WHERE book_id=?", (scanned["book_id"],))
        create_notification(
            connection, student["id"], "Book issued",
            f"{book['title']} was issued. It is due on {due.strftime('%d %b %Y')}.",
            email_kind="issue_confirmation",
            email_subject="Library book issue confirmation",
            dedupe_key=f"loan:{cursor.lastrowid}:issued",
        )
        connection.execute(
            "INSERT INTO qr_scans(book_id,admin_id,action,student_id,loan_id,created_at) VALUES(?,?,?,?,?,?)",
            (scanned["book_id"], admin["id"], "issue", student["id"], cursor.lastrowid, now.isoformat()),
        )
        connection.execute(
            "INSERT INTO activity_logs(admin_id,action,details,created_at) VALUES(?,?,?,?)",
            (admin["id"], "qr_issue", f"Issued {book['title']} to {student['email']}", now.isoformat()),
        )
    return {"message": "Book issued successfully", "loan_id": cursor.lastrowid,
            "due_at": due.isoformat(), "available_copies": available}


@router.post("/scan/return")
def return_from_scan(payload: ScanReturnRequest, request: Request):
    admin = require_admin(request)
    now = datetime.utcnow()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        scanned = resolve_scanned_code(connection, payload.code)
        if not scanned:
            raise HTTPException(status_code=404, detail="Scanned book code not found")
        loan = connection.execute(
            """SELECT * FROM loans WHERE book_id=? AND request_status='approved'
            AND return_status!='approved' ORDER BY borrowed_at DESC LIMIT 1""",
            (scanned["book_id"],),
        ).fetchone()
        if not loan:
            raise HTTPException(status_code=409, detail="No active issue exists for this book")
        if loan["return_status"] == "pending":
            raise HTTPException(status_code=409, detail="A return transaction is already pending")
        fine = 0.0
        if loan["due_at"]:
            overdue_days = max(0, (now - datetime.fromisoformat(loan["due_at"])).days)
            fine = overdue_days * 2.0
        book = connection.execute(
            "SELECT * FROM books WHERE book_id=?", (scanned["book_id"],)
        ).fetchone()
        available = min(book["total_copies"], book["available_copies"] + 1)
        connection.execute(
            "UPDATE loans SET return_status='approved',returned_at=?,fine=? WHERE id=?",
            (now.isoformat(), fine, loan["id"]),
        )
        connection.execute(
            "UPDATE books SET available_copies=?,status='available' WHERE book_id=?",
            (available, scanned["book_id"]),
        )
        create_notification(
            connection, loan["user_id"], "Book returned",
            f"{book['title']} was processed as returned. Fine: R{fine:.2f}" if fine else
            f"{book['title']} was processed as returned.",
            email_kind="return_confirmation",
            email_subject="Library book return confirmation",
            dedupe_key=f"loan:{loan['id']}:returned",
        )
        notify_available_reservation(connection, scanned["book_id"], book["title"])
        connection.execute(
            "INSERT INTO qr_scans(book_id,admin_id,action,student_id,loan_id,created_at) VALUES(?,?,?,?,?,?)",
            (scanned["book_id"], admin["id"], "return", loan["user_id"], loan["id"], now.isoformat()),
        )
        connection.execute(
            "INSERT INTO activity_logs(admin_id,action,details,created_at) VALUES(?,?,?,?)",
            (admin["id"], "qr_return", f"Returned {book['title']} for loan #{loan['id']}", now.isoformat()),
        )
    return {"message": "Book returned successfully", "loan_id": loan["id"],
            "fine": fine, "available_copies": available}


def notify(connection, user_id, title, message):
    create_notification(connection, user_id, title, message)


def notify_available_reservation(connection, book_id, book_title):
    book = connection.execute(
        "SELECT available_copies FROM books WHERE book_id=?", (book_id,)
    ).fetchone()
    if not book or book["available_copies"] <= 0:
        return
    reservation = connection.execute(
        """SELECT id,user_id FROM reservations WHERE book_id=? AND status='active'
        ORDER BY created_at,id LIMIT 1""",
        (book_id,),
    ).fetchone()
    if not reservation:
        return
    connection.execute(
        "UPDATE reservations SET status='notified' WHERE id=?",
        (reservation["id"],),
    )
    create_notification(
        connection, reservation["user_id"], "Reserved book available",
        f"A copy of {book_title} is available for you. Please visit the library.",
        email_kind="reservation_alerts",
        email_subject="Your reserved library book is available",
        dedupe_key=f"reservation:{reservation['id']}:available",
    )


def track_interaction(connection, user_id, book_id, interaction_type, weight=1.0):
    connection.execute(
        """INSERT INTO book_interactions(user_id,book_id,interaction_type,weight,created_at)
        VALUES(?,?,?,?,?)""",
        (user_id, book_id, interaction_type, weight, datetime.utcnow().isoformat()),
    )


@router.get("/recommendations/personalized")
def personalized_recommendations(request: Request, limit: int = 12):
    user = session_user(request)
    limit = max(1, min(24, limit))
    with get_connection() as connection:
        preferred = connection.execute(
            "SELECT favorite_categories FROM user_preferences WHERE user_id=?",
            (user["id"],),
        ).fetchone()
        explicit_categories = {
            item.strip().lower()
            for item in (preferred["favorite_categories"].split("|") if preferred else [])
            if item.strip()
        }

        history = connection.execute(
            """SELECT books.category,books.author,loans.request_status,loans.return_status
            FROM loans JOIN books ON books.book_id=loans.book_id
            WHERE loans.user_id=?""",
            (user["id"],),
        ).fetchall()
        category_scores = {}
        author_scores = {}
        for row in history:
            category_scores[row["category"].lower()] = category_scores.get(row["category"].lower(), 0) + (
                5 if row["request_status"] == "approved" else 2
            )
            author_scores[row["author"].lower()] = author_scores.get(row["author"].lower(), 0) + 3

        interactions = connection.execute(
            """SELECT books.category,books.author,book_interactions.interaction_type,
            book_interactions.weight
            FROM book_interactions JOIN books ON books.book_id=book_interactions.book_id
            WHERE book_interactions.user_id=?""",
            (user["id"],),
        ).fetchall()
        for row in interactions:
            category_scores[row["category"].lower()] = category_scores.get(row["category"].lower(), 0) + float(row["weight"])
            author_scores[row["author"].lower()] = author_scores.get(row["author"].lower(), 0) + float(row["weight"]) * 0.5

        active_ids = {
            row["book_id"] for row in connection.execute(
                """SELECT book_id FROM loans WHERE
                (user_id=? AND request_status='pending')
                OR (user_id=? AND request_status='approved' AND return_status!='approved')""",
                (user["id"], user["id"]),
            ).fetchall()
        }
        candidates = connection.execute(
            "SELECT * FROM books WHERE available_copies>0 ORDER BY popularity DESC"
        ).fetchall()

        scored = []
        for candidate_row in candidates:
            candidate = dict(candidate_row)
            if candidate["book_id"] in active_ids:
                continue
            category = candidate["category"].lower()
            author = candidate["author"].lower()
            score = (
                category_scores.get(category, 0) * 2.0
                + author_scores.get(author, 0) * 2.5
                + (6.0 if category in explicit_categories else 0)
                + float(candidate["popularity"]) * 0.15
            )
            if score > 0:
                scored.append((score, candidate))

        scored.sort(key=lambda item: (-item[0], item[1]["title"].lower()))
        items = [candidate for _, candidate in scored[:limit]]
        if len(items) < limit:
            existing = {item["book_id"] for item in items}
            for row in candidates:
                candidate = dict(row)
                if candidate["book_id"] not in existing and candidate["book_id"] not in active_ids:
                    items.append(candidate)
                    existing.add(candidate["book_id"])
                    if len(items) >= limit:
                        break
    return {"items": items, "algorithm": "category-and-author-preference-with-popularity"}


@router.get("/recommendations/trending")
def trending_recommendations(limit: int = 12):
    limit = max(1, min(24, limit))
    with get_connection() as connection:
        rows = connection.execute(
            """SELECT b.*, COUNT(l.id) AS recent_borrow_count
            FROM books b
            LEFT JOIN loans l ON l.book_id=b.book_id
            WHERE b.available_copies>0
            GROUP BY b.book_id
            ORDER BY recent_borrow_count DESC,b.popularity DESC,b.added_at DESC
            LIMIT ?""",
            (limit,),
        ).fetchall()
    return {"items": [dict(row) for row in rows]}


@router.get("/recommendations/similar/{book_id}")
def similar_recommendations(book_id: str, limit: int = 8):
    limit = max(1, min(16, limit))
    with get_connection() as connection:
        source = connection.execute("SELECT * FROM books WHERE book_id=?", (book_id,)).fetchone()
        if not source:
            raise HTTPException(status_code=404, detail="Book not found")
        candidates = connection.execute(
            "SELECT * FROM books WHERE book_id<>? AND available_copies>0",
            (book_id,),
        ).fetchall()
        scored = []
        for row in candidates:
            candidate = dict(row)
            score = 0.0
            if candidate["category"].lower() == source["category"].lower():
                score += 10
            if candidate["author"].lower() == source["author"].lower():
                score += 8
            score += float(candidate["popularity"]) * 0.1
            source_year = source["publication_year"] or 0
            candidate_year = candidate["publication_year"] or 0
            if source_year and candidate_year:
                score += max(0, 3 - abs(source_year - candidate_year) / 10)
            scored.append((score, candidate))
        scored.sort(key=lambda item: (-item[0], item[1]["title"].lower()))
    return {"items": [candidate for _, candidate in scored[:limit]]}


@router.get("/preferences")
def get_preferences(request: Request):
    user = session_user(request)
    with get_connection() as connection:
        row = connection.execute(
            "SELECT favorite_categories,updated_at FROM user_preferences WHERE user_id=?",
            (user["id"],),
        ).fetchone()
    if not row:
        return {"favorite_categories": [], "updated_at": None}
    return {
        "favorite_categories": [item for item in row["favorite_categories"].split("|") if item],
        "updated_at": row["updated_at"],
    }


@router.put("/preferences")
def update_preferences(payload: PreferencesRequest, request: Request):
    user = session_user(request)
    categories = sorted({category.strip() for category in payload.favorite_categories if category.strip()}, key=str.lower)
    with get_connection() as connection:
        connection.execute(
            """INSERT INTO user_preferences(user_id,favorite_categories,updated_at)
            VALUES(?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET
            favorite_categories=excluded.favorite_categories,
            updated_at=excluded.updated_at""",
            (user["id"], "|".join(categories), datetime.utcnow().isoformat()),
        )
    return {"favorite_categories": categories}


@router.post("/auth/register")
def register(payload: RegisterRequest):
    if not valid_email(payload.email):
        raise HTTPException(status_code=400, detail="Enter a valid email address")
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match")
    with get_connection() as connection:
        if connection.execute("SELECT id FROM users WHERE email=?", (payload.email.lower(),)).fetchone():
            raise HTTPException(status_code=409, detail="An account with this email already exists")
        connection.execute(
            "INSERT INTO users(full_name,email,password_hash,role,created_at) VALUES(?,?,?,?,?)",
            (payload.full_name, payload.email.lower(), hash_password(payload.password), "student", datetime.utcnow().isoformat()),
        )
    return {"message": "Registration successful"}


@router.post("/auth/login")
def login(payload: LoginRequest, request: Request, response: Response):
    if not valid_email(payload.email):
        raise HTTPException(status_code=400, detail="Enter a valid email address")
    email = payload.email.lower()
    client_ip = request.client.host if request.client else "unknown"
    attempt_keys = _login_attempt_keys(email, client_ip)
    now = datetime.utcnow()
    with get_connection() as connection:
        locked = _login_locked(connection, attempt_keys, now)
        row = connection.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    if locked:
        raise HTTPException(status_code=429, detail="Too many failed sign-in attempts. Try again later.")

    password_ok = verify_password(
        payload.password,
        row["password_hash"] if row and row["is_active"] else _dummy_hash(),
    )
    if row and row["is_active"] and password_hash_needs_rehash(row["password_hash"]):
        verify_password(payload.password, _dummy_hash())
    if not row or not row["is_active"] or not password_ok:
        if _record_login_failure(attempt_keys, now):
            raise HTTPException(status_code=429, detail="Too many failed sign-in attempts. Try again later.")
        raise HTTPException(status_code=401, detail="Invalid email or password")

    if password_hash_needs_rehash(row["password_hash"]):
        with get_connection() as connection:
            connection.execute(
                "UPDATE users SET password_hash=? WHERE id=?",
                (hash_password(payload.password), row["id"]),
            )
    token = secrets.token_urlsafe(48)
    lifetime = timedelta(days=7) if payload.remember else timedelta(hours=12)
    expires_at = (now + lifetime).isoformat()
    with get_connection() as connection:
        previous_token = request.cookies.get(SESSION_COOKIE)
        if previous_token and len(previous_token) <= 128:
            connection.execute(
                "DELETE FROM auth_sessions WHERE session_hash=?",
                (hashlib.sha256(previous_token.encode("utf-8")).hexdigest(),),
            )
        connection.execute(
            """INSERT INTO auth_sessions(session_hash,user_id,created_at,expires_at)
            VALUES(?,?,?,?)""",
            (hashlib.sha256(token.encode("utf-8")).hexdigest(), row["id"],
             now.isoformat(), expires_at),
        )
        connection.executemany(
            "DELETE FROM login_attempts WHERE attempt_key=?",
            [(key,) for key in attempt_keys],
        )
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        path="/",
        max_age=int(lifetime.total_seconds()),
    )
    return {"message": "Login successful", "user": user_row(row)}


@router.post("/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(SESSION_COOKIE)
    if token and len(token) <= 128:
        with get_connection() as connection:
            connection.execute(
                "DELETE FROM auth_sessions WHERE session_hash=?",
                (hashlib.sha256(token.encode("utf-8")).hexdigest(),),
            )
    response.delete_cookie(
        SESSION_COOKIE, path="/", secure=COOKIE_SECURE, httponly=True, samesite="lax"
    )
    return {"message": "Logged out"}


@router.post("/auth/password-reset/request")
def request_password_reset(payload: PasswordResetRequest, request: Request):
    if not valid_email(payload.email):
        raise HTTPException(status_code=400, detail="Enter a valid email address")
    email = payload.email.lower()
    now = datetime.utcnow()
    cutoff = (now - timedelta(hours=1)).isoformat()
    with get_connection() as connection:
        user = connection.execute(
            "SELECT id,email FROM users WHERE email=? AND is_active=1",
            (email,),
        ).fetchone()
        if user:
            requests_this_hour = connection.execute(
                """SELECT COUNT(*) FROM password_reset_tokens
                WHERE user_id=? AND created_at>=?""",
                (user["id"], cutoff),
            ).fetchone()[0]
            if requests_this_hour < 3:
                token = secrets.token_urlsafe(32)
                token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
                connection.execute(
                    """DELETE FROM email_outbox WHERE event_key IN (
                    SELECT 'password-reset:' || token_hash FROM password_reset_tokens
                    WHERE user_id=? AND used_at IS NULL)""",
                    (user["id"],),
                )
                connection.execute(
                    "UPDATE password_reset_tokens SET used_at=? WHERE user_id=? AND used_at IS NULL",
                    (now.isoformat(), user["id"]),
                )
                connection.execute(
                    """INSERT INTO password_reset_tokens(token_hash,user_id,created_at,expires_at)
                    VALUES(?,?,?,?)""",
                    (token_hash, user["id"], now.isoformat(),
                     (now + timedelta(minutes=30)).isoformat()),
                )
                base_url = os.getenv("APP_BASE_URL", str(request.base_url)).rstrip("/")
                reset_url = f"{base_url}/#reset_token={quote(token, safe='')}"
                connection.execute(
                    """INSERT INTO email_outbox
                    (recipient,subject,body,event_key,status,attempts,next_attempt_at,created_at)
                    VALUES(?,?,?,?,'pending',0,?,?)""",
                    (user["email"], "Reset your library password",
                     f"Use this one-time link within 30 minutes to reset your password:\n\n{reset_url}\n\nIf you did not request this, ignore this message.",
                     f"password-reset:{token_hash}", now.isoformat(), now.isoformat()),
                )
    return {"message": "If an active account matches that email, password reset instructions will be sent."}


@router.post("/auth/password-reset/confirm")
def confirm_password_reset(payload: PasswordResetCompleteRequest):
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match")
    token_hash = hashlib.sha256(payload.token.encode("utf-8")).hexdigest()
    now = datetime.utcnow()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        reset = connection.execute(
            """SELECT user_id,expires_at,used_at FROM password_reset_tokens
            WHERE token_hash=?""",
            (token_hash,),
        ).fetchone()
        if not reset or reset["used_at"] or reset["expires_at"] <= now.isoformat():
            raise HTTPException(status_code=400, detail="Reset link is invalid or expired")
        updated = connection.execute(
            "UPDATE users SET password_hash=? WHERE id=? AND is_active=1",
            (hash_password(payload.password), reset["user_id"]),
        )
        if updated.rowcount != 1:
            raise HTTPException(status_code=400, detail="Reset link is invalid or expired")
        connection.execute(
            "UPDATE password_reset_tokens SET used_at=? WHERE token_hash=?",
            (now.isoformat(), token_hash),
        )
        connection.execute(
            "DELETE FROM email_outbox WHERE event_key=?",
            (f"password-reset:{token_hash}",),
        )
        connection.execute("DELETE FROM auth_sessions WHERE user_id=?", (reset["user_id"],))
        connection.execute(
            """INSERT INTO activity_logs(admin_id,action,details,created_at)
            VALUES(NULL,'password_reset',?,?)""",
            (f"Password reset for account #{reset['user_id']}", now.isoformat()),
        )
    return {"message": "Password reset successful. Please sign in with your new password."}


@router.get("/auth/me")
def me(request: Request):
    return session_user(request)


@router.post("/chatbot")
def library_chatbot(payload: ChatbotRequest, request: Request):
    user = session_user(request)
    if not payload.message.strip():
        raise HTTPException(status_code=422, detail="Message cannot be blank")
    return answer_library_question(user, payload.message)


@router.get("/digital-books/categories")
def digital_book_categories(request: Request):
    session_user(request)
    with get_connection() as connection:
        rows = connection.execute(
            "SELECT DISTINCT category FROM digital_books ORDER BY lower(category)"
        ).fetchall()
    return [row["category"] for row in rows]


@router.get("/digital-books/my")
def my_digital_books(request: Request):
    user = session_user(request)
    with get_connection() as connection:
        rows = connection.execute(
            """SELECT digital_books.*,history.first_read_at,history.last_read_at,history.read_count
            FROM digital_reading_history AS history
            JOIN digital_books ON digital_books.id=history.digital_book_id
            WHERE history.user_id=? ORDER BY history.last_read_at DESC""",
            (user["id"],),
        ).fetchall()
    return {"items": [public_digital_book(row) for row in rows]}


@router.get("/digital-books")
def digital_books(
    request: Request,
    page: int = 1,
    limit: int = 20,
    search: str = "",
    category: str = "",
    sort: str = "popular",
):
    session_user(request)
    page = max(1, page)
    limit = max(1, min(50, limit))
    clauses = ["rights_status='public_domain_us'"]
    params = []
    if search.strip():
        term = f"%{search.strip().lower()}%"
        clauses.append("(lower(title) LIKE ? OR lower(author) LIKE ? OR lower(description) LIKE ?)")
        params.extend([term, term, term])
    if category.strip():
        clauses.append("category=?")
        params.append(category.strip())
    order_by = {
        "popular": "download_count DESC,title COLLATE NOCASE",
        "title": "title COLLATE NOCASE",
        "recent": "synced_at DESC,title COLLATE NOCASE",
    }.get(sort, "download_count DESC,title COLLATE NOCASE")
    where = " AND ".join(clauses)
    with get_connection() as connection:
        total = connection.execute(
            f"SELECT COUNT(*) FROM digital_books WHERE {where}", params
        ).fetchone()[0]
        rows = connection.execute(
            f"SELECT * FROM digital_books WHERE {where} ORDER BY {order_by} LIMIT ? OFFSET ?",
            [*params, limit, (page - 1) * limit],
        ).fetchall()
    return {
        "items": [public_digital_book(row) for row in rows],
        "total": total,
        "page": page,
        "pages": (total + limit - 1) // limit,
    }


@router.get("/digital-books/{digital_book_id}/read")
def read_digital_book(digital_book_id: int, request: Request, format: str = "html"):
    user = session_user(request)
    if format not in {"html", "pdf", "text"}:
        raise HTTPException(status_code=404, detail="This reading format is not available")
    now = datetime.utcnow().isoformat()
    with get_connection() as connection:
        book = connection.execute(
            "SELECT * FROM digital_books WHERE id=? AND rights_status='public_domain_us'",
            (digital_book_id,),
        ).fetchone()
        if not book:
            raise HTTPException(status_code=404, detail="Digital book not found")
        url = resolve_digital_format(book, format)
        if not url:
            raise HTTPException(status_code=404, detail="This reading format is not available")
        connection.execute(
            """INSERT INTO digital_reading_history(
                user_id,digital_book_id,first_read_at,last_read_at,read_count
            ) VALUES(?,?,?,?,1)
            ON CONFLICT(user_id,digital_book_id) DO UPDATE SET
                last_read_at=excluded.last_read_at,
                read_count=digital_reading_history.read_count+1""",
            (user["id"], digital_book_id, now, now),
        )
    return RedirectResponse(url, status_code=302)


@router.get("/digital-books/{digital_book_id}/download")
def download_digital_book(
    digital_book_id: int, request: Request, format: str = "epub"
):
    session_user(request)
    if format not in {"epub", "pdf"}:
        raise HTTPException(status_code=404, detail="This download format is not available")
    with get_connection() as connection:
        book = connection.execute(
            "SELECT * FROM digital_books WHERE id=? AND rights_status='public_domain_us'",
            (digital_book_id,),
        ).fetchone()
    if not book:
        raise HTTPException(status_code=404, detail="Digital book not found")
    url = resolve_digital_format(book, format)
    if not url:
        raise HTTPException(status_code=404, detail="This download format is not available")
    return RedirectResponse(url, status_code=302)


@router.get("/dashboard")
def dashboard(request: Request):
    require_admin(request)
    now = datetime.utcnow()
    with get_connection() as connection:
        total = connection.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        available = connection.execute("SELECT COALESCE(SUM(available_copies),0) FROM books").fetchone()[0]
        issued = connection.execute("SELECT COUNT(*) FROM loans WHERE request_status='approved' AND return_status='none'").fetchone()[0]
        students = connection.execute("SELECT COUNT(*) FROM users WHERE role='student'").fetchone()[0]
        pending_borrow = connection.execute("SELECT COUNT(*) FROM loans WHERE request_status='pending'").fetchone()[0]
        pending_return = connection.execute("SELECT COUNT(*) FROM loans WHERE return_status='pending'").fetchone()[0]
        overdue = connection.execute(
            "SELECT COUNT(*) FROM loans WHERE request_status='approved' AND return_status='none' "
            "AND due_at IS NOT NULL AND due_at < ?", (now.isoformat(),)
        ).fetchone()[0]
        recent = [dict(row) for row in connection.execute(
            """SELECT * FROM books
            ORDER BY CASE WHEN TRIM(cover_url) <> '' THEN 0 ELSE 1 END, added_at DESC
            LIMIT 8"""
        )]
        popular = [dict(row) for row in connection.execute(
            "SELECT * FROM books ORDER BY popularity DESC, title ASC LIMIT 8"
        )]
    return {
        "total_books": total, "available_books": available, "issued_books": issued,
        "overdue_books": overdue, "total_users": students,
        "pending_borrow_requests": pending_borrow, "pending_return_requests": pending_return,
        "recent": recent, "popular": popular,
    }


def analytics_period(start_date: str | None, end_date: str | None):
    today = datetime.utcnow().date()
    month_index = today.year * 12 + today.month - 1 - 11
    default_start = date(month_index // 12, month_index % 12 + 1, 1)
    if any(value and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) for value in (start_date, end_date)):
        raise HTTPException(status_code=400, detail="Dates must use YYYY-MM-DD format")
    try:
        start = date.fromisoformat(start_date) if start_date else default_start
        end = date.fromisoformat(end_date) if end_date else today
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Dates must use YYYY-MM-DD format") from error
    if start > end:
        raise HTTPException(status_code=400, detail="Start date must be on or before end date")
    return start, end


def build_analytics_report(start: date, end: date):
    start_text, end_text = start.isoformat(), end.isoformat()
    now = datetime.utcnow().isoformat()
    with get_connection() as connection:
        summary = {
            "total_books": connection.execute("SELECT COUNT(*) FROM books").fetchone()[0],
            "available_books": connection.execute(
                "SELECT COUNT(*) FROM books WHERE available_copies > 0"
            ).fetchone()[0],
            "available_copies": connection.execute(
                "SELECT COALESCE(SUM(available_copies),0) FROM books"
            ).fetchone()[0],
            "issued_books": connection.execute(
                """SELECT COUNT(*) FROM loans WHERE request_status='approved'
                AND return_status!='approved'"""
            ).fetchone()[0],
            "registered_students": connection.execute(
                "SELECT COUNT(*) FROM users WHERE role='student'"
            ).fetchone()[0],
        }
        most_borrowed = [dict(row) for row in connection.execute(
            """SELECT books.book_id,books.title,books.author,COUNT(loans.id) AS borrow_count
            FROM loans JOIN books ON books.book_id=loans.book_id
            WHERE loans.request_status='approved' AND loans.borrowed_at IS NOT NULL
            AND date(loans.borrowed_at) BETWEEN ? AND ?
            GROUP BY books.book_id ORDER BY borrow_count DESC,books.title LIMIT 10""",
            (start_text, end_text),
        )]
        most_active = [dict(row) for row in connection.execute(
            """SELECT users.id AS user_id,users.full_name,users.email,
            COUNT(loans.id) AS borrow_count
            FROM loans JOIN users ON users.id=loans.user_id
            WHERE loans.request_status='approved' AND loans.borrowed_at IS NOT NULL
            AND date(loans.borrowed_at) BETWEEN ? AND ?
            GROUP BY users.id ORDER BY borrow_count DESC,users.full_name LIMIT 10""",
            (start_text, end_text),
        )]
        overdue_books = [dict(row) for row in connection.execute(
            """SELECT loans.id AS loan_id,books.title,books.book_id,users.full_name,
            users.email,loans.due_at,
            CAST(julianday(?) - julianday(loans.due_at) AS INTEGER) AS overdue_days
            FROM loans JOIN books ON books.book_id=loans.book_id
            JOIN users ON users.id=loans.user_id
            WHERE loans.request_status='approved' AND loans.return_status!='approved'
            AND loans.due_at IS NOT NULL AND loans.due_at < ?
            AND date(loans.due_at) BETWEEN ? AND ?
            ORDER BY loans.due_at""",
            (now, now, start_text, end_text),
        )]
        categories = [dict(row) for row in connection.execute(
            """SELECT category,COUNT(*) AS book_count,
            COALESCE(SUM(total_copies),0) AS total_copies,
            COALESCE(SUM(available_copies),0) AS available_copies
            FROM books GROUP BY category ORDER BY book_count DESC,category"""
        )]
        borrowed_by_month = {
            row["month"]: row["total"] for row in connection.execute(
                """SELECT strftime('%Y-%m',borrowed_at) AS month,COUNT(*) AS total
                FROM loans WHERE request_status='approved' AND borrowed_at IS NOT NULL
                AND date(borrowed_at) BETWEEN ? AND ? GROUP BY month""",
                (start_text, end_text),
            )
        }
        returned_by_month = {
            row["month"]: row["total"] for row in connection.execute(
                """SELECT strftime('%Y-%m',returned_at) AS month,COUNT(*) AS total
                FROM loans WHERE returned_at IS NOT NULL
                AND date(returned_at) BETWEEN ? AND ? GROUP BY month""",
                (start_text, end_text),
            )
        }
        fine_rows = {
            row["month"]: {"fine_total": row["fine_total"], "fine_count": row["fine_count"]}
            for row in connection.execute(
                """SELECT strftime('%Y-%m',returned_at) AS month,
                COALESCE(SUM(fine),0) AS fine_total,
                SUM(CASE WHEN fine > 0 THEN 1 ELSE 0 END) AS fine_count
                FROM loans WHERE returned_at IS NOT NULL
                AND date(returned_at) BETWEEN ? AND ? GROUP BY month""",
                (start_text, end_text),
            )
        }
        fine_total = connection.execute(
            """SELECT COALESCE(SUM(fine),0) FROM loans WHERE returned_at IS NOT NULL
            AND date(returned_at) BETWEEN ? AND ?""",
            (start_text, end_text),
        ).fetchone()[0]

    months = []
    current = date(start.year, start.month, 1)
    last_month = date(end.year, end.month, 1)
    while current <= last_month:
        key = current.strftime("%Y-%m")
        fine_stats = fine_rows.get(key, {})
        months.append({
            "month": key,
            "borrowed": borrowed_by_month.get(key, 0),
            "returned": returned_by_month.get(key, 0),
            "fine_total": fine_stats.get("fine_total", 0),
            "fine_count": fine_stats.get("fine_count", 0),
        })
        current = date(current.year + (current.month == 12), current.month % 12 + 1, 1)

    return {
        "start_date": start_text,
        "end_date": end_text,
        "summary": summary,
        "most_borrowed_books": most_borrowed,
        "most_active_students": most_active,
        "monthly_statistics": months,
        "overdue_books": overdue_books,
        "category_statistics": categories,
        "fine_statistics": {"total_collected": fine_total, "monthly": months},
    }


@router.get("/admin/analytics")
def admin_analytics(request: Request, start_date: str | None = None, end_date: str | None = None):
    require_admin(request)
    start, end = analytics_period(start_date, end_date)
    return build_analytics_report(start, end)


@router.post("/admin/backup")
def create_admin_database_backup(request: Request):
    admin = require_admin(request)
    from backup_database import create_database_backup

    backup = create_database_backup()
    now = datetime.utcnow().isoformat()
    with get_connection() as connection:
        connection.execute(
            "INSERT INTO activity_logs(admin_id,action,details,created_at) VALUES(?,?,?,?)",
            (admin["id"], "database_backup_created", backup.name, now),
        )
    return {"filename": backup.name, "created_at": now}


@router.get("/admin/analytics/export.xlsx")
def export_analytics_excel(
    request: Request, start_date: str | None = None, end_date: str | None = None
):
    require_admin(request)
    start, end = analytics_period(start_date, end_date)
    report = build_analytics_report(start, end)
    workbook = Workbook()
    overview = workbook.active
    overview.title = "Overview"
    overview.append(["Library analytics", f"{report['start_date']} to {report['end_date']}"])
    overview.append(["Metric", "Value"])
    for label, key in (
        ("Total books", "total_books"),
        ("Available titles", "available_books"),
        ("Available copies", "available_copies"),
        ("Currently issued", "issued_books"),
        ("Registered students", "registered_students"),
        ("Fines collected", "total_collected"),
    ):
        value = report["fine_statistics"]["total_collected"] if key == "total_collected" else report["summary"][key]
        overview.append([label, value])

    def add_sheet(title, headers, rows):
        sheet = workbook.create_sheet(title)
        sheet.append(headers)
        for row in rows:
            sheet.append([
                f"'{value}" if isinstance(value, str) and value.startswith(("=", "+", "-", "@")) else value
                for value in row
            ])

    add_sheet("Monthly", ["Month", "Borrowed", "Returned", "Fines collected", "Fine count"], [
        [row["month"], row["borrowed"], row["returned"], row["fine_total"], row["fine_count"]]
        for row in report["monthly_statistics"]
    ])
    add_sheet("Most borrowed", ["Book ID", "Title", "Author", "Borrow count"], [
        [row["book_id"], row["title"], row["author"], row["borrow_count"]]
        for row in report["most_borrowed_books"]
    ])
    add_sheet("Active students", ["Student", "Email", "Borrow count"], [
        [row["full_name"], row["email"], row["borrow_count"]]
        for row in report["most_active_students"]
    ])
    add_sheet("Overdue", ["Loan ID", "Book", "Book ID", "Student", "Email", "Due", "Overdue days"], [
        [row["loan_id"], row["title"], row["book_id"], row["full_name"], row["email"],
         row["due_at"], row["overdue_days"]]
        for row in report["overdue_books"]
    ])
    add_sheet("Categories", ["Category", "Titles", "Total copies", "Available copies"], [
        [row["category"], row["book_count"], row["total_copies"], row["available_copies"]]
        for row in report["category_statistics"]
    ])
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    filename = f"library-analytics-{report['start_date']}-to-{report['end_date']}.xlsx"
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/admin/analytics/export.pdf")
def export_analytics_pdf(
    request: Request, start_date: str | None = None, end_date: str | None = None
):
    require_admin(request)
    start, end = analytics_period(start_date, end_date)
    report = build_analytics_report(start, end)
    output = BytesIO()
    document = SimpleDocTemplate(
        output, pagesize=landscape(letter), rightMargin=0.45 * inch,
        leftMargin=0.45 * inch, topMargin=0.45 * inch, bottomMargin=0.45 * inch,
    )
    styles = getSampleStyleSheet()
    story = [
        Paragraph("Library Analytics Report", styles["Title"]),
        Paragraph(f"Reporting period: {report['start_date']} to {report['end_date']}", styles["Normal"]),
        Spacer(1, 12),
    ]

    def add_table(title, headers, rows):
        story.append(Paragraph(title, styles["Heading2"]))
        data = [headers] + (rows or [["No records for this period"] + [""] * (len(headers) - 1)])
        table = Table(data, repeatRows=1, hAlign="LEFT")
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#174b35")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#dedfd6")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f1e7")]),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        story.extend([table, Spacer(1, 12)])

    summary = report["summary"]
    add_table("Current overview", ["Total books", "Available titles", "Available copies", "Currently issued", "Students", "Fines collected"], [[
        summary["total_books"], summary["available_books"], summary["available_copies"], summary["issued_books"],
        summary["registered_students"], f"R{report['fine_statistics']['total_collected']:.2f}",
    ]])
    add_table("Monthly borrowing, returns and fines", ["Month", "Borrowed", "Returned", "Fines"], [
        [row["month"], row["borrowed"], row["returned"], f"R{row['fine_total']:.2f}"]
        for row in report["monthly_statistics"]
    ])
    add_table("Most borrowed books", ["Book", "Author", "Borrows"], [
        [row["title"], row["author"], row["borrow_count"]] for row in report["most_borrowed_books"]
    ])
    add_table("Most active students", ["Student", "Email", "Borrows"], [
        [row["full_name"], row["email"], row["borrow_count"]]
        for row in report["most_active_students"]
    ])
    add_table("Overdue books", ["Book", "Student", "Email", "Due", "Days overdue"], [
        [row["title"], row["full_name"], row["email"], row["due_at"], row["overdue_days"]]
        for row in report["overdue_books"]
    ])
    add_table("Category inventory", ["Category", "Titles", "Total copies", "Available"], [
        [row["category"], row["book_count"], row["total_copies"], row["available_copies"]]
        for row in report["category_statistics"]
    ])
    document.build(story)
    output.seek(0)
    filename = f"library-analytics-{report['start_date']}-to-{report['end_date']}.pdf"
    return StreamingResponse(
        output, media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/books")
def books(page: int = 1, limit: int = 24, search: str = "", category: str = "",
          author: str = "", status: str = "", sort: str = "title"):
    page = max(1, page)
    limit = max(1, min(100, limit))
    clauses = []
    params = []
    if search:
        clauses.append("(lower(title) LIKE ? OR lower(author) LIKE ?)")
        params += [f"%{search.lower()}%", f"%{search.lower()}%"]
    if category:
        clauses.append("category=?")
        params.append(category)
    if author:
        clauses.append("lower(author) LIKE ?")
        params.append(f"%{author.lower()}%")
    if status == "available":
        clauses.append("available_copies>0")
    elif status == "issued":
        clauses.append("available_copies=0")
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    order = {"year": "publication_year DESC", "author": "author ASC", "popular": "popularity DESC"}.get(sort, "title ASC")
    with get_connection() as connection:
        total = connection.execute(f"SELECT COUNT(*) FROM books{where}", params).fetchone()[0]
        rows = connection.execute(
            f"SELECT * FROM books{where} ORDER BY {order} LIMIT ? OFFSET ?",
            params + [limit, (page - 1) * limit],
        ).fetchall()
    return {"items": [dict(row) for row in rows], "total": total, "page": page,
            "pages": max(1, (total + limit - 1) // limit), "limit": limit}


@router.get("/books/{book_id}")
def book_detail(book_id: str, request: Request = None):
    with get_connection() as connection:
        row = connection.execute("SELECT * FROM books WHERE book_id=?", (book_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Book not found")
        if request is not None:
            try:
                user = session_user(request)
                track_interaction(connection, user["id"], book_id, "view", 1.0)
            except HTTPException:
                pass
        reviews = [dict(review) for review in connection.execute(
            "SELECT reviews.*, users.full_name FROM reviews JOIN users ON users.id=reviews.user_id "
            "WHERE book_id=? ORDER BY created_at DESC", (book_id,)
        )]
        average = connection.execute(
            "SELECT ROUND(AVG(rating),1) FROM reviews WHERE book_id=?", (book_id,)
        ).fetchone()[0]
    return {**dict(row), "reviews": reviews, "average_rating": average or 0}


@router.post("/books")
def create_book(payload: BookRequest, request: Request):
    admin = require_admin(request)
    with get_connection() as connection:
        if payload.isbn:
            duplicate = connection.execute("SELECT book_id FROM books WHERE isbn=?", (payload.isbn,)).fetchone()
            if duplicate:
                raise HTTPException(status_code=409, detail="A book with this ISBN already exists")
        if connection.execute(
            "SELECT book_id FROM books WHERE lower(title)=lower(?) AND lower(author)=lower(?)",
            (payload.title, payload.author),
        ).fetchone():
            raise HTTPException(status_code=409, detail="This book already exists")
        connection.execute(
            """INSERT INTO books(book_id,title,author,status,category,description,publication_year,
            cover_url,added_at,isbn,publisher,total_copies,available_copies,ebook_url)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (payload.book_id, payload.title, payload.author,
             "available" if payload.total_copies else "issued", payload.category,
             payload.description, payload.publication_year, payload.cover_url,
             datetime.utcnow().isoformat(), payload.isbn, payload.publisher,
             payload.total_copies, payload.total_copies, payload.ebook_url),
        )
        connection.execute(
            "INSERT INTO activity_logs(admin_id,action,details,created_at) VALUES(?,?,?,?)",
            (admin["id"], "book_added", f"Added {payload.title}", datetime.utcnow().isoformat()),
        )
    return book_detail(payload.book_id)


@router.put("/books/{book_id}")
def update_book(book_id: str, payload: BookRequest, request: Request):
    admin = require_admin(request)
    with get_connection() as connection:
        row = connection.execute("SELECT * FROM books WHERE book_id=?", (book_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Book not found")
        issued = row["total_copies"] - row["available_copies"]
        if payload.total_copies < issued:
            raise HTTPException(status_code=400, detail="Total copies cannot be lower than issued copies")
        available = max(0, payload.total_copies - issued)
        connection.execute(
            """UPDATE books SET title=?,author=?,category=?,description=?,publication_year=?,
            isbn=?,publisher=?,cover_url=?,ebook_url=?,total_copies=?,available_copies=?,
            status=? WHERE book_id=?""",
            (payload.title, payload.author, payload.category, payload.description,
             payload.publication_year, payload.isbn, payload.publisher, payload.cover_url,
             payload.ebook_url, payload.total_copies, available,
             "available" if available else "issued", book_id),
        )
        connection.execute(
            "INSERT INTO activity_logs(admin_id,action,details,created_at) VALUES(?,?,?,?)",
            (admin["id"], "book_updated", f"Updated {payload.title}", datetime.utcnow().isoformat()),
        )
    return book_detail(book_id)


@router.delete("/books/{book_id}")
def delete_book(book_id: str, request: Request):
    admin = require_admin(request)
    with get_connection() as connection:
        active = connection.execute(
            "SELECT id FROM loans WHERE book_id=? AND request_status='approved' "
            "AND return_status='none'", (book_id,)
        ).fetchone()
        if active:
            raise HTTPException(status_code=409, detail="This book has active loans and cannot be deleted")
        row = connection.execute("SELECT title FROM books WHERE book_id=?", (book_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Book not found")
        connection.execute("DELETE FROM loans WHERE book_id=?", (book_id,))
        connection.execute("DELETE FROM reservations WHERE book_id=?", (book_id,))
        connection.execute("DELETE FROM reviews WHERE book_id=?", (book_id,))
        connection.execute("DELETE FROM books WHERE book_id=?", (book_id,))
        connection.execute(
            "INSERT INTO activity_logs(admin_id,action,details,created_at) VALUES(?,?,?,?)",
            (admin["id"], "book_deleted", f"Deleted {row['title']}", datetime.utcnow().isoformat()),
        )
    return {"deleted": book_id}


@router.post("/books/{book_id}/cover")
async def upload_cover(book_id: str, request: Request, file: UploadFile = File(...)):
    admin = require_admin(request)
    if file.content_type not in {"image/jpeg", "image/png", "image/webp"}:
        raise HTTPException(status_code=400, detail="Upload a valid JPG, PNG, or WEBP image")
    with get_connection() as connection:
        book = connection.execute(
            "SELECT title FROM books WHERE book_id=?", (book_id,)
        ).fetchone()
    if not book:
        raise HTTPException(status_code=404, detail="Book not found")

    if file.size is not None and file.size > MAX_COVER_BYTES:
        await file.close()
        raise HTTPException(status_code=413, detail="Cover image must be smaller than 5 MB")
    content = await file.read(MAX_COVER_BYTES + 1)
    await file.close()
    if not content or len(content) > MAX_COVER_BYTES:
        raise HTTPException(status_code=413, detail="Cover image must be smaller than 5 MB")
    try:
        with Image.open(BytesIO(content)) as image:
            image.verify()
        with Image.open(BytesIO(content)) as image:
            if image.format not in {"JPEG", "PNG", "WEBP"}:
                raise HTTPException(status_code=400, detail="Unsupported image format")
            if image.width * image.height > MAX_COVER_PIXELS:
                raise HTTPException(status_code=400, detail="Image dimensions are too large")
            image_format = image.format
            extension = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}[image_format]
            output = BytesIO()
            converted = image.convert("RGB" if image_format == "JPEG" else "RGBA")
            converted.save(output, format=image_format)
            safe_content = output.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise HTTPException(status_code=400, detail="The uploaded file is not a valid image") from error

    name = f"{uuid4().hex}{extension}"
    destination = UPLOAD_DIR / name
    destination.write_bytes(safe_content)
    cover_url = f"/static/uploads/{name}"
    with get_connection() as connection:
        connection.execute("UPDATE books SET cover_url=? WHERE book_id=?", (cover_url, book_id))
        connection.execute(
            "INSERT INTO activity_logs(admin_id,action,details,created_at) VALUES(?,?,?,?)",
            (admin["id"], "book_cover_uploaded", f"Updated cover for {book['title']}",
             datetime.utcnow().isoformat()),
        )
    return {"cover_url": cover_url}


@router.post("/loans/{book_id}/request")
def borrow_request(book_id: str, request: Request):
    user = session_user(request)
    now = datetime.utcnow()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        book = connection.execute("SELECT * FROM books WHERE book_id=?", (book_id,)).fetchone()
        if not book:
            raise HTTPException(status_code=404, detail="Book not found")
        if book["available_copies"] <= 0:
            raise HTTPException(status_code=409, detail="No copies are currently available")
        duplicate = connection.execute(
            "SELECT id FROM loans WHERE book_id=? AND user_id=? "
            "AND (request_status='pending' OR (request_status='approved' AND return_status!='approved'))",
            (book_id, user["id"]),
        ).fetchone()
        if duplicate:
            raise HTTPException(status_code=409, detail="A borrow or active loan already exists for this book")
        active = connection.execute(
            "SELECT COUNT(*) FROM loans WHERE user_id=? "
            "AND request_status='approved' AND return_status='none'",
            (user["id"],),
        ).fetchone()[0]
        limit = connection.execute(
            "SELECT borrowing_limit FROM users WHERE id=?", (user["id"],)
        ).fetchone()["borrowing_limit"]
        if active >= limit:
            raise HTTPException(status_code=409, detail=f"Borrowing limit of {limit} books reached")
        cursor = connection.execute(
            """INSERT INTO loans(book_id,user_id,borrowed_at,due_at,requested_at,
            request_status,return_status) VALUES(?,?,?,?,?,?,?)""",
            (book_id, user["id"], None, None, now.isoformat(), "pending", "none"),
        )
        track_interaction(connection, user["id"], book_id, "borrow_request", 4.0)
        notify(connection, user["id"], "Borrow request submitted",
               f"Your request for {book['title']} is awaiting administrator approval.")
    return {"message": "Borrow request submitted", "loan_id": cursor.lastrowid}


@router.post("/loans/{loan_id}/approve")
def approve_borrow(loan_id: int, request: Request):
    admin = require_admin(request)
    now = datetime.utcnow()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        loan = connection.execute("SELECT * FROM loans WHERE id=? AND request_status='pending'", (loan_id,)).fetchone()
        if not loan:
            raise HTTPException(status_code=404, detail="Pending borrow request not found")
        book = connection.execute("SELECT * FROM books WHERE book_id=?", (loan["book_id"],)).fetchone()
        if book["available_copies"] <= 0:
            raise HTTPException(status_code=409, detail="No copies remain")
        due = now + timedelta(days=14)
        available = book["available_copies"] - 1
        connection.execute(
            "UPDATE loans SET request_status='approved',borrowed_at=?,due_at=?,approved_at=? WHERE id=?",
            (now.isoformat(), due.isoformat(), now.isoformat(), loan_id),
        )
        connection.execute(
            "UPDATE books SET available_copies=?,status=? WHERE book_id=?",
            (available, "available" if available else "issued", loan["book_id"]),
        )
        connection.execute("UPDATE books SET popularity=popularity+1 WHERE book_id=?", (loan["book_id"],))
        create_notification(
            connection, loan["user_id"], "Borrow request approved",
            f"{book['title']} was issued to you. It is due on {due.strftime('%d %b %Y')}.",
            email_kind="issue_confirmation",
            email_subject="Library book issue confirmation",
            dedupe_key=f"loan:{loan_id}:issued",
        )
        connection.execute(
            "INSERT INTO activity_logs(admin_id,action,details,created_at) VALUES(?,?,?,?)",
            (admin["id"], "borrow_approved", f"Approved loan #{loan_id}", now.isoformat()),
        )
    return {"message": "Borrow request approved", "due_at": due.isoformat()}


@router.post("/loans/{loan_id}/reject")
def reject_borrow(loan_id: int, request: Request, reason: str = "Request rejected"):
    admin = require_admin(request)
    with get_connection() as connection:
        loan = connection.execute("SELECT * FROM loans WHERE id=? AND request_status='pending'", (loan_id,)).fetchone()
        if not loan:
            raise HTTPException(status_code=404, detail="Pending borrow request not found")
        connection.execute(
            "UPDATE loans SET request_status='rejected',rejected_reason=? WHERE id=?",
            (reason, loan_id),
        )
        notify(connection, loan["user_id"], "Borrow request rejected", reason)
        connection.execute(
            "INSERT INTO activity_logs(admin_id,action,details,created_at) VALUES(?,?,?,?)",
            (admin["id"], "borrow_rejected", f"Rejected loan #{loan_id}: {reason}", datetime.utcnow().isoformat()),
        )
    return {"message": "Borrow request rejected"}


@router.post("/loans/{loan_id}/return-request")
def return_request(loan_id: int, request: Request):
    user = session_user(request)
    with get_connection() as connection:
        loan = connection.execute(
            "SELECT * FROM loans WHERE id=? AND user_id=? AND request_status='approved'",
            (loan_id, user["id"]),
        ).fetchone()
        if not loan:
            raise HTTPException(status_code=404, detail="Active loan not found")
        if loan["return_status"] == "pending":
            raise HTTPException(status_code=409, detail="A return request is already pending")
        if loan["return_status"] == "approved":
            raise HTTPException(status_code=409, detail="This book has already been returned")
        connection.execute(
            "UPDATE loans SET return_status='pending',return_requested_at=? WHERE id=?",
            (datetime.utcnow().isoformat(), loan_id),
        )
        notify(connection, user["id"], "Return request submitted",
               "Your return request is awaiting administrator confirmation.")
    return {"message": "Return request submitted"}


@router.post("/loans/{loan_id}/return")
def approve_return(loan_id: int, request: Request):
    admin = require_admin(request)
    now = datetime.utcnow()
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        loan = connection.execute(
            "SELECT * FROM loans WHERE id=? AND request_status='approved' "
            "AND return_status='pending'", (loan_id,)
        ).fetchone()
        if not loan:
            raise HTTPException(status_code=404, detail="Pending return request not found")
        book = connection.execute("SELECT * FROM books WHERE book_id=?", (loan["book_id"],)).fetchone()
        fine = 0.0
        if loan["due_at"]:
            due = datetime.fromisoformat(loan["due_at"])
            overdue_days = max(0, (now - due).days)
            fine = overdue_days * 2.0
        available = min(book["total_copies"], book["available_copies"] + 1)
        connection.execute(
            "UPDATE loans SET return_status='approved',returned_at=?,fine=? WHERE id=?",
            (now.isoformat(), fine, loan_id),
        )
        connection.execute(
            "UPDATE books SET available_copies=?,status='available' WHERE book_id=?",
            (available, loan["book_id"]),
        )
        create_notification(
            connection, loan["user_id"], "Book returned",
            f"Your return was confirmed. Fine: R{fine:.2f}" if fine else "Your book was returned successfully.",
            email_kind="return_confirmation",
            email_subject="Library book return confirmation",
            dedupe_key=f"loan:{loan_id}:returned",
        )
        notify_available_reservation(connection, loan["book_id"], book["title"])
        connection.execute(
            "INSERT INTO activity_logs(admin_id,action,details,created_at) VALUES(?,?,?,?)",
            (admin["id"], "return_approved", f"Approved return #{loan_id}", now.isoformat()),
        )
    return {"message": "Return approved", "fine": fine}


@router.get("/loans")
def loans(request: Request):
    user = session_user(request)
    now = datetime.utcnow()
    with get_connection() as connection:
        if user["role"] == "admin":
            rows = connection.execute(
                """SELECT loans.*, users.full_name,users.email,books.title,books.author,
                books.cover_url FROM loans JOIN users ON users.id=loans.user_id
                JOIN books ON books.book_id=loans.book_id ORDER BY loans.requested_at DESC"""
            ).fetchall()
        else:
            rows = connection.execute(
                """SELECT loans.*, users.full_name,users.email,books.title,books.author,
                books.cover_url FROM loans JOIN users ON users.id=loans.user_id
                JOIN books ON books.book_id=loans.book_id WHERE loans.user_id=? 
                ORDER BY loans.requested_at DESC""", (user["id"],)
            ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["remaining_days"] = None
        item["overdue"] = False
        if item["due_at"] and item["return_status"] != "approved":
            due = datetime.fromisoformat(item["due_at"])
            item["remaining_days"] = (due - now).days
            item["overdue"] = due < now
        result.append(item)
    return result


@router.post("/reservations/{book_id}")
def reserve_book(book_id: str, request: Request):
    user = session_user(request)
    with get_connection() as connection:
        if connection.execute("SELECT 1 FROM books WHERE book_id=?", (book_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail="Book not found")
        if connection.execute(
            "SELECT 1 FROM reservations WHERE book_id=? AND user_id=?", (book_id, user["id"])
        ).fetchone():
            raise HTTPException(status_code=409, detail="You have already reserved this book")
        now = datetime.utcnow()
        connection.execute(
            "INSERT INTO reservations(book_id,user_id,status,created_at,expires_at) VALUES(?,?,?,?,?)",
            (book_id, user["id"], "active", now.isoformat(), (now + timedelta(days=7)).isoformat()),
        )
        track_interaction(connection, user["id"], book_id, "reservation", 3.0)
    return {"message": "Book reserved"}


@router.get("/reservations")
def reservations(request: Request):
    user = session_user(request)
    with get_connection() as connection:
        if user["role"] == "admin":
            rows = connection.execute(
                "SELECT reservations.*,users.full_name,books.title FROM reservations "
                "JOIN users ON users.id=reservations.user_id JOIN books ON books.book_id=reservations.book_id "
                "ORDER BY reservations.created_at DESC"
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT reservations.*,users.full_name,books.title FROM reservations "
                "JOIN users ON users.id=reservations.user_id JOIN books ON books.book_id=reservations.book_id "
                "WHERE reservations.user_id=? ORDER BY reservations.created_at DESC", (user["id"],)
            ).fetchall()
    return [dict(row) for row in rows]


@router.post("/books/{book_id}/reviews")
def review_book(book_id: str, payload: ReviewRequest, request: Request):
    user = session_user(request)
    with get_connection() as connection:
        if connection.execute("SELECT 1 FROM books WHERE book_id=?", (book_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail="Book not found")
        connection.execute(
            """INSERT INTO reviews(book_id,user_id,rating,comment,created_at) VALUES(?,?,?,?,?)
            ON CONFLICT(book_id,user_id) DO UPDATE SET rating=excluded.rating,
            comment=excluded.comment,created_at=excluded.created_at""",
            (book_id, user["id"], payload.rating, payload.comment, datetime.utcnow().isoformat()),
        )
        track_interaction(connection, user["id"], book_id, "review",
                          weight=float(payload.rating))
    return {"message": "Review saved"}


@router.get("/notifications")
def notifications(request: Request):
    user = session_user(request)
    with get_connection() as connection:
        rows = connection.execute(
            "SELECT * FROM notifications WHERE user_id=? ORDER BY created_at DESC", (user["id"],)
        ).fetchall()
    return [dict(row) for row in rows]


@router.get("/notifications/center")
def notification_center(request: Request, limit: int = 50, offset: int = 0):
    user = session_user(request)
    limit = max(1, min(100, limit))
    offset = max(0, offset)
    with get_connection() as connection:
        unread = connection.execute(
            "SELECT COUNT(*) FROM notifications WHERE user_id=? AND is_read=0",
            (user["id"],),
        ).fetchone()[0]
        rows = connection.execute(
            """SELECT id,title,message,is_read,created_at FROM notifications
            WHERE user_id=? ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?""",
            (user["id"], limit, offset),
        ).fetchall()
    return {"unread_count": unread, "items": [dict(row) for row in rows]}


@router.post("/notifications/read")
def read_notifications(request: Request):
    user = session_user(request)
    with get_connection() as connection:
        connection.execute("UPDATE notifications SET is_read=1 WHERE user_id=?", (user["id"],))
    return {"message": "Notifications marked read"}


@router.post("/notifications/{notification_id}/read")
def read_notification(notification_id: int, request: Request):
    user = session_user(request)
    with get_connection() as connection:
        result = connection.execute(
            "UPDATE notifications SET is_read=1 WHERE id=? AND user_id=?",
            (notification_id, user["id"]),
        )
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail="Notification not found")
    return {"message": "Notification marked read"}


@router.get("/notification-preferences")
def get_notification_preferences(request: Request):
    user = session_user(request)
    now = datetime.utcnow().isoformat()
    with get_connection() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO notification_preferences(user_id,updated_at) VALUES(?,?)",
            (user["id"], now),
        )
        row = connection.execute(
            """SELECT email_enabled,issue_confirmation,return_confirmation,due_reminders,
            overdue_alerts,reservation_alerts FROM notification_preferences WHERE user_id=?""",
            (user["id"],),
        ).fetchone()
    return {key: bool(row[key]) for key in row.keys()}


@router.put("/notification-preferences")
def update_notification_preferences(payload: NotificationPreferencesRequest, request: Request):
    user = session_user(request)
    values = (
        user["id"], int(payload.email_enabled), int(payload.issue_confirmation),
        int(payload.return_confirmation), int(payload.due_reminders),
        int(payload.overdue_alerts), int(payload.reservation_alerts),
        datetime.utcnow().isoformat(),
    )
    with get_connection() as connection:
        connection.execute(
            """INSERT INTO notification_preferences
            (user_id,email_enabled,issue_confirmation,return_confirmation,due_reminders,
            overdue_alerts,reservation_alerts,updated_at) VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET email_enabled=excluded.email_enabled,
            issue_confirmation=excluded.issue_confirmation,
            return_confirmation=excluded.return_confirmation,
            due_reminders=excluded.due_reminders,overdue_alerts=excluded.overdue_alerts,
            reservation_alerts=excluded.reservation_alerts,updated_at=excluded.updated_at""",
            values,
        )
    return payload.model_dump()


@router.get("/users")
def users(request: Request):
    require_admin(request)
    with get_connection() as connection:
        rows = connection.execute(
            "SELECT id,full_name,email,role,created_at,borrowing_limit,is_active FROM users ORDER BY created_at DESC"
        ).fetchall()
    return [dict(row) for row in rows]


@router.patch("/users/{user_id}")
def update_user(user_id: int, request: Request, is_active: bool | None = None, borrowing_limit: int | None = None):
    admin = require_admin(request)
    if user_id == admin["id"] and is_active is False:
        raise HTTPException(status_code=400, detail="You cannot deactivate your own administrator account")
    with get_connection() as connection:
        row = connection.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="User not found")
        if is_active is not None:
            connection.execute("UPDATE users SET is_active=? WHERE id=?", (1 if is_active else 0, user_id))
            if not is_active:
                connection.execute("DELETE FROM auth_sessions WHERE user_id=?", (user_id,))
        if borrowing_limit is not None:
            if borrowing_limit < 1:
                raise HTTPException(status_code=400, detail="Borrowing limit must be at least 1")
            connection.execute("UPDATE users SET borrowing_limit=? WHERE id=?", (borrowing_limit, user_id))
        connection.execute(
            "INSERT INTO activity_logs(admin_id,action,details,created_at) VALUES(?,?,?,?)",
            (admin["id"], "user_updated", f"Updated user #{user_id}", datetime.utcnow().isoformat()),
        )
    return {"message": "User updated"}


@router.get("/activity")
def activity(request: Request):
    require_admin(request)
    with get_connection() as connection:
        rows = connection.execute(
            "SELECT * FROM activity_logs ORDER BY created_at DESC LIMIT 100"
        ).fetchall()
    return [dict(row) for row in rows]
