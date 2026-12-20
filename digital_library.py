import json
from urllib.parse import urlparse


_FORMAT_TYPES = {
    "text/html": "html",
    "text/plain": "text",
    "application/pdf": "pdf",
    "application/epub+zip": "epub",
}
_GUTENBERG_HOSTS = {"www.gutenberg.org", "gutenberg.org"}
_GUTENBERG_PATHS = ("/ebooks/", "/files/", "/cache/epub/")


def trusted_open_library_cover(url):
    if not isinstance(url, str):
        return False
    parsed = urlparse(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname == "covers.openlibrary.org"
        and parsed.path.startswith("/b/id/")
        and parsed.path.endswith("-L.jpg")
    )


def trusted_gutenberg_url(url):
    if not isinstance(url, str):
        return False
    parsed = urlparse(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname in _GUTENBERG_HOSTS
        and parsed.path.startswith(_GUTENBERG_PATHS)
    )


def available_gutenberg_formats(record):
    result = {}
    for mime_type, url in record.get("formats", {}).items():
        normalized_type = mime_type.split(";", 1)[0].strip().lower()
        format_name = _FORMAT_TYPES.get(normalized_type)
        if format_name and format_name not in result and trusted_gutenberg_url(url):
            result[format_name] = url
    return result


def open_library_description(value):
    if isinstance(value, dict):
        value = value.get("value", "")
    return value.strip() if isinstance(value, str) else ""


def build_digital_book(gutenberg_record, open_library_record=None):
    if gutenberg_record.get("copyright") is not False:
        return None
    formats = available_gutenberg_formats(gutenberg_record)
    if not formats:
        return None

    title = str(gutenberg_record.get("title") or "").strip()
    if not title:
        return None
    authors = [
        person["name"].strip()
        for person in gutenberg_record.get("authors", [])
        if person.get("name")
    ]
    subjects = gutenberg_record.get("bookshelves") or gutenberg_record.get("subjects") or []
    category = str(subjects[0]).strip() if subjects else "Uncategorized"
    summaries = gutenberg_record.get("summaries") or []
    description = next((summary.strip() for summary in summaries if summary.strip()), "")
    metadata_source = "Project Gutenberg"
    cover_url = ""
    publication_year = None

    if open_library_record:
        open_library_summary = open_library_description(open_library_record.get("description"))
        if not description and open_library_summary:
            description = open_library_summary
        cover_id = open_library_record.get("cover_i")
        if isinstance(cover_id, int) and cover_id > 0:
            cover_url = f"https://covers.openlibrary.org/b/id/{cover_id}-L.jpg"
        year = open_library_record.get("first_publish_year")
        if isinstance(year, int) and 0 < year <= 9999:
            publication_year = year
        if cover_url or open_library_summary or publication_year:
            metadata_source = "Project Gutenberg + Open Library"
    if not cover_url:
        cover_url = next(
            (
                url for mime_type, url in gutenberg_record.get("formats", {}).items()
                if mime_type.split(";", 1)[0].strip().lower() == "image/jpeg"
                and trusted_gutenberg_url(url)
            ),
            "",
        )

    if not description:
        description = "Subjects: " + "; ".join(str(subject) for subject in subjects[:5]) if subjects else (
            "Public-domain book record from Project Gutenberg; no summary is available."
        )

    return {
        "provider": "project_gutenberg",
        "provider_id": str(gutenberg_record["id"]),
        "title": title,
        "author": "; ".join(authors) or "Unknown",
        "description": description,
        "category": category or "Uncategorized",
        "cover_url": cover_url,
        "provider_url": f"https://www.gutenberg.org/ebooks/{gutenberg_record['id']}",
        "formats_json": json.dumps(formats, separators=(",", ":"), sort_keys=True),
        "publication_year": publication_year,
        "language": next(iter(gutenberg_record.get("languages") or []), ""),
        "download_count": max(0, int(gutenberg_record.get("download_count") or 0)),
        "rights_status": "public_domain_us",
        "metadata_source": metadata_source,
    }


def public_digital_book(row):
    item = dict(row)
    formats = json.loads(item.pop("formats_json"))
    if not trusted_open_library_cover(item.get("cover_url")) and not trusted_gutenberg_url(item.get("cover_url")):
        item["cover_url"] = ""
    item["available_formats"] = sorted(formats)
    item["read_format"] = next(
        (format_name for format_name in ("html", "pdf", "text") if format_name in formats),
        None,
    )
    return item


def resolve_digital_format(row, format_name):
    formats = json.loads(row["formats_json"])
    url = formats.get(format_name)
    return url if trusted_gutenberg_url(url) else None
