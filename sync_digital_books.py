import argparse
import json
import re
import time
from datetime import datetime
from difflib import SequenceMatcher
from urllib.parse import urlencode
from urllib.error import URLError
from urllib.request import Request, urlopen

from database import get_connection, initialize_database
from digital_library import build_digital_book


GUTENDEX_URL = "https://gutendex.com/books/"
OPEN_LIBRARY_URL = "https://openlibrary.org/search.json"
USER_AGENT = "OliveLibraryDigitalCatalog/1.0"


def fetch_json(url):
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urlopen(request, timeout=20) as response:
            return json.load(response)
    except (TimeoutError, URLError) as error:
        raise RuntimeError(f"Unable to reach the public ebook metadata service: {url}") from error


def normalized_words(value):
    return set(re.findall(r"[a-z0-9]+", value.casefold()))


def find_open_library_match(title, author):
    query = urlencode({
        "q": f'title:"{title}" author:"{author}"',
        "fields": "title,author_name,first_publish_year,cover_i,description",
        "limit": 5,
    })
    result = fetch_json(f"{OPEN_LIBRARY_URL}?{query}")
    title_words = normalized_words(title)
    author_words = normalized_words(author)
    candidates = []
    for candidate in result.get("docs", []):
        candidate_title = str(candidate.get("title") or "")
        title_score = SequenceMatcher(
            None, " ".join(sorted(title_words)), " ".join(sorted(normalized_words(candidate_title)))
        ).ratio()
        candidate_authors = set()
        for candidate_author in candidate.get("author_name", []):
            candidate_authors.update(normalized_words(candidate_author))
        author_match = not author_words or bool(author_words & candidate_authors)
        if title_score >= 0.85 and author_match:
            candidates.append((title_score, candidate))
    return max(candidates, key=lambda match: match[0])[1] if candidates else None


def sync_digital_books(limit):
    initialize_database()
    imported = []
    page = 1
    open_library_available = True
    while len(imported) < limit:
        query = urlencode({
            "copyright": "false",
            "languages": "en",
            "sort": "popular",
            "page": page,
        })
        result = fetch_json(f"{GUTENDEX_URL}?{query}")
        records = result.get("results", [])
        if not records:
            break
        for record in records:
            if record.get("copyright") is not False:
                continue
            digital_book = build_digital_book(record)
            if not digital_book:
                continue
            authors = record.get("authors") or []
            author = authors[0].get("name", "") if authors else ""
            if open_library_available:
                try:
                    open_library_record = find_open_library_match(record.get("title", ""), author)
                except (TimeoutError, URLError) as error:
                    print(f"Open Library enrichment unavailable; continuing with Gutenberg metadata: {error}")
                    open_library_available = False
                    open_library_record = None
                digital_book = build_digital_book(record, open_library_record)
            imported.append(digital_book)
            print(f"Prepared: {digital_book['title']}")
            if len(imported) >= limit:
                break
            time.sleep(1.0)
        if not result.get("next"):
            break
        page += 1

    synced_at = datetime.utcnow().isoformat()
    with get_connection() as connection:
        connection.executemany(
            """INSERT INTO digital_books(
                provider,provider_id,title,author,description,category,cover_url,provider_url,
                formats_json,publication_year,language,download_count,rights_status,
                metadata_source,synced_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(provider,provider_id) DO UPDATE SET
                title=excluded.title,
                author=excluded.author,
                description=excluded.description,
                category=excluded.category,
                cover_url=excluded.cover_url,
                provider_url=excluded.provider_url,
                formats_json=excluded.formats_json,
                publication_year=excluded.publication_year,
                language=excluded.language,
                download_count=excluded.download_count,
                rights_status=excluded.rights_status,
                metadata_source=excluded.metadata_source,
                synced_at=excluded.synced_at""",
            [
                (
                    book["provider"], book["provider_id"], book["title"], book["author"],
                    book["description"], book["category"], book["cover_url"], book["provider_url"],
                    book["formats_json"], book["publication_year"], book["language"],
                    book["download_count"], book["rights_status"], book["metadata_source"], synced_at,
                )
                for book in imported
            ],
        )
    print(f"Synced {len(imported)} Project Gutenberg public-domain records.")


def main():
    parser = argparse.ArgumentParser(
        description="Sync public-domain Project Gutenberg ebooks and Open Library metadata."
    )
    parser.add_argument("--limit", type=int, default=32, help="Maximum number of ebooks to sync (1-500).")
    args = parser.parse_args()
    if not 1 <= args.limit <= 500:
        parser.error("--limit must be between 1 and 500")
    sync_digital_books(args.limit)


if __name__ == "__main__":
    main()
