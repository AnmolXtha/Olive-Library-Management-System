import json
from urllib.parse import quote
from urllib.request import Request, urlopen


SUBJECTS = [
    ("Programming and Software Development", "computer programming"),
    ("Computer Science", "computer science"),
    ("Artificial Intelligence", "artificial intelligence"),
    ("Machine Learning", "machine learning"),
    ("Data Science", "data science"),
    ("Cyber Security", "computer security"),
    ("Cloud Computing", "cloud computing"),
    ("Business and Management", "business"),
    ("Self Improvement", "self help"),
    ("Science and Technology", "science"),
    ("Fiction and Novels", "fiction"),
    ("History", "history"),
    ("Education", "education"),
    ("Finance", "finance"),
]


def fetch_json(url):
    request = Request(url, headers={"User-Agent": "OliveLibrary/2027 (local university project)"})
    with urlopen(request, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def first_value(values, default=""):
    if isinstance(values, list) and values:
        return str(values[0])
    return str(values) if values else default


def fetch_catalog(limit_per_subject=18):
    records = []
    seen_titles = set()
    seen_isbns = set()

    for category, subject in SUBJECTS:
        try:
            data = fetch_json(
                "https://openlibrary.org/search.json?"
                f"subject={quote(subject)}&limit={limit_per_subject}&fields="
                "key,title,author_name,first_publish_year,isbn,publisher,"
                "cover_i,cover_edition_key,first_sentence,ebook_access,ia"
            )
        except Exception:
            continue

        for index, item in enumerate(data.get("docs", [])):
            title = str(item.get("title") or "").strip()
            author = first_value(item.get("author_name"), "Unknown")
            isbn = first_value(item.get("isbn"), "")
            title_key = (title.lower(), author.lower())
            if not title or title_key in seen_titles:
                continue
            if isbn and isbn in seen_isbns:
                continue

            seen_titles.add(title_key)
            if isbn:
                seen_isbns.add(isbn)

            cover_id = item.get("cover_i")
            cover_edition = item.get("cover_edition_key")
            if isbn:
                cover_url = f"https://covers.openlibrary.org/b/isbn/{isbn}-L.jpg"
            elif cover_id:
                cover_url = f"https://covers.openlibrary.org/b/id/{cover_id}-L.jpg"
            elif cover_edition:
                cover_url = f"https://covers.openlibrary.org/b/olid/{cover_edition}-L.jpg"
            else:
                cover_url = ""

            sentence = item.get("first_sentence")
            if isinstance(sentence, list):
                description = first_value(sentence, "")
            else:
                description = str(sentence or "").strip()
            if not description:
                description = f"A {category.lower()} title by {author}, published by {first_value(item.get('publisher'), 'an established publisher')}."

            ebook_url = ""
            ia_values = item.get("ia")
            if item.get("ebook_access") == "public" and isinstance(ia_values, list) and ia_values:
                ebook_url = f"https://archive.org/details/{ia_values[0]}"

            record_id = isbn or str(item.get("key") or "").rstrip("/").split("/")[-1]
            if not record_id:
                record_id = f"{category[:3].upper()}-{len(records) + 1:04d}"
            records.append({
                "book_id": f"B-{record_id}",
                "title": title,
                "author": author,
                "category": category,
                "description": description,
                "publication_year": item.get("first_publish_year"),
                "isbn": isbn,
                "publisher": first_value(item.get("publisher"), "Unknown"),
                "cover_url": cover_url,
                "ebook_url": ebook_url,
                "copies": 2 + (index % 4),
            })

            if len(records) >= 230:
                break
        if len(records) >= 230:
            break

    return records
