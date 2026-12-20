"""Offline TF-IDF based content search for the existing SQLite book catalogue.

No external model, paid API, internet, or user data is needed. All ranks are
calculated from the current catalogue; no generated book titles are invented.
"""
import math
import re
from collections import Counter

STOP = {"the", "a", "an", "and", "for", "of", "in", "on", "to", "with", "i", "me", "my", "you", "want", "need", "find", "show", "suggest", "recommend", "book", "books", "about", "please", "learn", "learning", "easy", "beginner", "friendly", "introduction"}
ALIASES = {"ai": "artificial intelligence", "ml": "machine learning", "coding": "programming", "programmer": "programming", "websites": "web development", "website": "web development", "frontend": "html css javascript", "backend": "server programming", "data science": "data analysis statistics machine learning", "beginner": "introductory basics foundations", "beginners": "introductory basics foundations"}


def _tokens(text):
    text = str(text or "").lower()
    for key, replacement in sorted(ALIASES.items(), key=lambda pair: -len(pair[0])):
        text = re.sub(r"\b" + re.escape(key) + r"\b", f" {key} {replacement} ", text)
    words = re.findall(r"[a-z0-9]+", text)
    return [word for word in words if len(word) > 1 and word not in STOP]


def rank_books(query, books, limit=5, available_only=False):
    """Return existing catalogue rows ranked by TF-IDF cosine similarity."""
    limit = max(1, min(int(limit), 24))
    if not query.strip():
        return []
    docs = []
    for original in books:
        book = dict(original)
        if available_only and int(book.get("available_copies") or 0) <= 0:
            continue
        # Increase influence of the title/category without affecting stored data.
        text = " ".join([
            (str(book.get("title") or "") + " ") * 2,
            (str(book.get("category") or "") + " ") * 2,
            str(book.get("author") or ""),
            str(book.get("description") or ""),
        ])
        docs.append((book, Counter(_tokens(text))))
    if not docs:
        return []
    query_counts = Counter(_tokens(query))
    if not query_counts:
        return []
    df = Counter()
    for _, counts in docs:
        df.update(counts.keys())
    n = len(docs)
    idf = {word: math.log((n + 1) / (freq + 1)) + 1 for word, freq in df.items()}
    qvec = {word: (1 + math.log(freq)) * idf.get(word, 0) for word, freq in query_counts.items() if word in idf}
    qnorm = math.sqrt(sum(value ** 2 for value in qvec.values()))
    if not qnorm:
        return []
    ranked = []
    for book, counts in docs:
        vec = {word: (1 + math.log(freq)) * idf[word] for word, freq in counts.items()}
        norm = math.sqrt(sum(value ** 2 for value in vec.values()))
        score = (sum(value * vec.get(word, 0) for word, value in qvec.items()) / (qnorm * norm)) if norm else 0
        if score > 0:
            ranked.append((score, book))
    ranked.sort(key=lambda item: (-item[0], item[1].get("title", "").casefold()))
    return [{**book, "relevance_score": round(score, 4)} for score, book in ranked[:limit]]


def search_catalog(query, limit=5, available_only=False):
    from database import get_connection
    with get_connection() as connection:
        books = connection.execute("SELECT * FROM books").fetchall()
    return rank_books(query, books, limit, available_only)
