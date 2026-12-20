import re
from datetime import datetime

from database import get_connection
from semantic_search import rank_books


_STOP_WORDS = {
    "a", "about", "an", "and", "any", "are", "author", "available", "availability",
    "book", "books", "describe", "description", "detail", "details",
    "by", "can", "category", "check", "do", "does", "find", "for", "from", "have", "how",
    "give", "in", "info", "information", "is", "it", "know", "look", "many", "me",
    "of", "on", "please", "provide", "read", "search", "show", "summary", "tell",
    "the", "there", "title", "to", "want", "what", "which", "who", "with", "written",
    "you",
}


def _normalized(value):
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def _query_terms(message):
    words = _normalized(message).split()
    return " ".join(word for word in words if word not in _STOP_WORDS)


def _book_results(connection, message, available_only=False):
    categories = connection.execute(
        "SELECT DISTINCT category FROM books ORDER BY lower(category)"
    ).fetchall()
    matched_category = next(
        (
            row["category"] for row in categories
            if f" {_normalized(row['category'])} " in f" {_normalized(message)} "
        ),
        None,
    )
    clauses = []
    params = []
    if available_only:
        clauses.append("available_copies > 0")
    if matched_category:
        clauses.append("category = ?")
        params.append(matched_category)

    terms = _query_terms(message).split()
    if not terms and not matched_category and not available_only:
        return []
    for term in terms:
        pattern = f"%{term}%"
        clauses.append("(lower(title) LIKE ? OR lower(author) LIKE ? OR lower(category) LIKE ?)")
        params.extend([pattern, pattern, pattern])
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = connection.execute(
        """SELECT book_id,title,author,category,description,publication_year,
        isbn,publisher,total_copies,available_copies FROM books"""
        + where
        + " ORDER BY title COLLATE NOCASE LIMIT 5",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def _mentioned_title(rows, message):
    normalized_message = f" {_normalized(message)} "
    return [
        row for row in rows
        if f" {_normalized(row['title'])} " in normalized_message
    ]


def _loan_status(connection, user_id, message):
    rows = connection.execute(
        """SELECT loans.id,loans.book_id,books.title,books.author,
        loans.request_status,loans.return_status,loans.borrowed_at,
        loans.due_at,loans.return_requested_at
        FROM loans JOIN books ON books.book_id=loans.book_id
        WHERE loans.user_id=? ORDER BY loans.requested_at DESC LIMIT 20""",
        (user_id,),
    ).fetchall()
    matches = [dict(row) for row in rows]
    titles = _mentioned_title(matches, message)
    if titles:
        matches = titles
    elif any(word in _normalized(message).split() for word in ("active", "current", "currently")):
        matches = [
            row for row in matches
            if row["request_status"] in {"pending", "approved"}
            and row["return_status"] != "approved"
        ]
    now = datetime.utcnow()
    results = []
    for row in matches[:10]:
        state = row["request_status"].replace("_", " ").title()
        if row["request_status"] == "approved":
            state = "Returned" if row["return_status"] == "approved" else "Issued"
            if row["return_status"] == "pending":
                state = "Return requested"
        remaining_days = None
        overdue = False
        if row["due_at"] and row["return_status"] != "approved":
            due = datetime.fromisoformat(row["due_at"])
            remaining_days = (due.date() - now.date()).days
            overdue = due < now
            if overdue:
                state = "Overdue"
        results.append({
            "title": row["title"],
            "author": row["author"],
            "status": state,
            "borrowed_at": row["borrowed_at"],
            "due_at": row["due_at"],
            "remaining_days": remaining_days,
            "overdue": overdue,
        })
    if not results:
        return {
            "message": "I couldn't find matching borrowing records for your account.",
            "loans": [],
        }
    return {
        "message": f"I found {len(results)} borrowing record(s) for your account.",
        "loans": results,
    }


def answer_library_question(user, message):
    text = message.strip()
    normalized = _normalized(text)
    words = set(normalized.split())
    asks_personal_loan = (
        "my" in words
        and bool(words & {"borrow", "borrowed", "loan", "loans", "return", "due", "overdue", "status", "issued"})
    ) or any(phrase in normalized for phrase in (
        "i borrowed", "i have borrowed", "books i borrowed", "my borrowing",
        "borrowing status", "loan status", "my return date", "my due date",
        "due date", "return date", "my loan", "check my loans",
    ))

    with get_connection() as connection:
        if asks_personal_loan:
            return _loan_status(connection, user["id"], text)

        catalog = [
            dict(row) for row in connection.execute(
                """SELECT book_id,title,author,category,description,publication_year,
                isbn,publisher,total_copies,available_copies FROM books"""
            )
        ]
        exact_titles = _mentioned_title(catalog, text)
        if exact_titles:
            if words & {"category", "categories", "genre", "genres"}:
                details = "; ".join(
                    f"{book['title']}: {book['category']}" for book in exact_titles
                )
                return {"message": details, "books": exact_titles}
            return {
                "message": f"I found {len(exact_titles)} matching book(s) in the library.",
                "books": exact_titles,
            }

        if words & {"category", "categories", "genre", "genres"}:
            rows = connection.execute(
                "SELECT DISTINCT category FROM books ORDER BY lower(category)"
            ).fetchall()
            categories = [row["category"] for row in rows]
            return {
                "message": "Book categories in the library:",
                "categories": categories,
            }

        rule_question = (
            bool(words & {"rule", "rules", "policy", "policies", "fine", "fines",
                          "renew", "renewal", "reserve", "reservation"})
            or "how many" in normalized
            or "how long" in normalized
            or "how do i return" in normalized
            or "return a book" in normalized
            or "borrow limit" in normalized
        )
        if rule_question:
            if words & {"fine", "fines"}:
                return {
                    "message": "The current late-return fine is R2 per overdue day. It is calculated when library staff confirms a return.",
                }
            if words & {"reserve", "reservation"}:
                return {
                    "message": "You can reserve a book from its details when no copies are available. Reservations expire after 7 days.",
                }
            return {
                "message": (
                    f"Your account's borrowing limit is {user.get('borrowing_limit', 5)} active books. "
                    "A borrowing request must be approved by library staff. Approved loans are due 14 days "
                    "after approval. To return a book, submit a return request from the Borrowing page; "
                    "staff confirms the return. The current overdue fine is R2 per day."
                ),
            }

        available_only = bool(words & {"available", "availability", "stock"})
        books = _book_results(connection, text, available_only=available_only)
        if books:
            return {
                "message": f"I found {len(books)} matching book(s) in the library.",
                "books": books,
            }

        if words & {"hour", "hours", "open", "location", "address", "contact"}:
            return {
                "message": "Library hours and contact information have not been configured here. Please contact library staff directly.",
            }
        # Fallback to content-based retrieval when exact keyword matches fail.
        # This only returns books present in the catalogue.
        smart_matches = rank_books(text, catalog, limit=5, available_only=available_only)
        if smart_matches:
            return {
                "message": f"I found {len(smart_matches)} related book(s) based on their titles and descriptions.",
                "books": smart_matches,
                "algorithm": "offline-tfidf-cosine",
            }

        return {
            "message": (
                "I couldn't find a matching book in this library's catalogue. "
                "Try a shorter title or the author's name. I can only answer from "
                "this library's collection."
            ),
        }
