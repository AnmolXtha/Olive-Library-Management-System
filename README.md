# Security and deployment

The application no longer provisions a published administrator password. On first startup, set `LIBRARY_ADMIN_PASSWORD` to a unique 16–128 character secret and optionally set `LIBRARY_ADMIN_EMAIL` (default `admin@library.com`). If an existing database has not completed this bootstrap, its admin accounts are disabled until a password is configured; set the environment values and restart to rotate/enable the configured administrator. After bootstrap, change passwords with the recovery flow rather than relying on the bootstrap variable.

Passwords use PBKDF2-HMAC-SHA256 with 600,000 iterations. Existing hashes are verified and upgraded on successful login. New registrations and reset passwords require at least 12 characters. Sessions are random, stored server-side only as SHA-256 token hashes, expire after 12 hours or 7 days with “Remember me,” and are invalidated on logout, password reset, expiry, or account deactivation. Login attempts are limited to five per 15-minute account/IP and IP window.

Password recovery uses one-time, hashed, 30-minute tokens and the existing durable SMTP outbox. The API response does not reveal whether an email exists. Configure SMTP (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, and `SMTP_FROM`) for delivery; reset requests are limited to three per account per hour. Used reset links are invalidated and their queued message is removed; sent reset message bodies are scrubbed from the outbox.

Browser mutations require same-origin requests and a matching `library_csrf` cookie / `X-CSRF-Token` header. The app supplies the header automatically. HTTPS deployments must set `APP_ENV=production`, `APP_BASE_URL=https://your-library-host`, and `COOKIE_SECURE=true`, and terminate TLS at a trusted proxy. Production startup refuses an insecure URL or an uninitialized admin account. For local HTTP development only, set `APP_ENV=development`, `APP_BASE_URL=http://127.0.0.1:8000`, and `COOKIE_SECURE=false`. The example file is reference-only; the application does not load it automatically.

The API uses parameterized SQL for user-controlled values, validates bounded request fields and HTTPS book links, and returns security headers including a content security policy. Cover uploads are admin-only, limited to 5 MB and 20 megapixels, decoded and re-encoded as JPG/PNG/WEBP, and stored under generated names. Admin actions are recorded in the activity log. Student loan, reservation, notification, and digital-reading queries remain scoped to the current account.

Administrators can create a consistent SQLite backup from **Analytics → Create backup** (`POST /api/admin/backup`). Backups default to the project’s ignored `backups/` directory, or can be directed with `LIBRARY_BACKUP_DIR`; locations inside the public `web/` directory are rejected. Backups are integrity-checked and use restrictive file permissions where supported. Protect the backup directory with operating-system ACLs and encrypted storage; copy verified backups to a separate protected system on an operational schedule.

Run the security regression tests with:

```powershell
python -m pytest test\test_security.py -q
```

# Email notifications

The FastAPI application keeps in-app notifications and email messages in SQLite. Email delivery uses the standard SMTP client with credentials read only from environment variables. Copy `.env.example` as a reference and set `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, and TLS options in the environment where Uvicorn runs. Do not commit credentials.

The background worker checks for due-soon and overdue loans every five minutes and dispatches the durable email outbox with retry/backoff. Without SMTP configuration, in-app notifications continue to work and emails remain queued. Notification types can be enabled or disabled from the account notification settings.

# Analytics and reporting

Administrators can open **Analytics** in the dashboard to review current inventory and student totals, date-filtered borrowing and return activity, most borrowed books, most active students, overdue loans, category inventory, and collected fines. Monthly charts and report tables use the selected date range. PDF and Excel downloads are generated from the SQLite data; printing is available from the same view.

The corresponding admin-only API is `GET /api/admin/analytics` with optional `start_date` and `end_date` parameters in `YYYY-MM-DD` format. Downloads are available at `/api/admin/analytics/export.pdf` and `/api/admin/analytics/export.xlsx` with the same filters. An omitted date range defaults to the current month and the preceding eleven months.

# Smart Library Assistant

The authenticated floating assistant searches the physical-book catalogue, reports live copy availability and categories, explains current borrowing rules, and answers borrowing-status or due-date questions using only the signed-in user's loans. Its database-backed endpoint is `POST /api/chatbot` with a JSON body such as `{"message":"Is The Hobbit available?"}`. Messages must contain 1–500 non-whitespace characters. No external AI service is used; responses are based on current SQLite records and configured library rules.

# Digital library

Digital eBooks are stored in their own `digital_books` and `digital_reading_history` tables; they are not added to physical inventory or borrowing counts. To import up to 32 popular English Project Gutenberg records, run:

```powershell
python sync_digital_books.py
```

Use `python sync_digital_books.py --limit 100` to import more. The sync only accepts records Gutendex marks `copyright=false` (public domain in the United States), and only retains HTML/text reading or PDF/EPUB links hosted by Project Gutenberg. Open Library is used only to enrich matching public-domain records with edition metadata and cover images; its lending/catalogue links are not treated as free downloads. The Digital Library page includes a jurisdiction notice because public-domain status can differ outside the United States.

The script requires network access to Gutendex and Open Library. If a service is unavailable, it reports an error or continues without Open Library enrichment; no unverified fallback titles or download links are inserted. Opening an online reading link records a user-scoped entry in **My Digital Books**.

# 📚 Assignment 14-  Peer Review, Onboarding,
and Open-Source Collaboration
## 🚀 Getting Started
This project was prepared for open-source collaboration as part of Assignment 14. The following enhancements were completed:

✅ **CONTRIBUTING.md** – Provides setup, coding standards, and how to submit PRs  
✅ **Labeled Issues** – 
- `good-first-issue` (5+ beginner-friendly tasks)  
- `feature-request` (3+ ideas for improvement)  
✅ **ROADMAP.md** – Future features like Redis caching, pagination, and authentication  
✅ **README.md** – Improved with setup, CI/CD, contribution guide, feature table  
✅ **LICENSE** – Open-source license added (MIT)  
✅ **Peer Sharing** – Repository shared with classmates for stars/forks and feedback  
✅ **Reflection** – Written reflection in `REFLECTION.md` about the collaboration experience  
✅ **VOTING_RESULTS.md** – Will track GitHub stars and forks from classmates


### Clone and Install
git clone https://github.com/SibusisoLebatla/library-management-system

# 📚 Assignment 13- Implementing CI/CD with
GitHub Actions
## ✅ CI/CD Pipeline (GitHub Actions)

### 💡 How it Works
- **Triggers on**: Every push and PR to `main`
- **Runs**: Unit tests and integration tests
- **Blocks**: Merges to `main` if tests fail
- **Builds**: Artifact on successful merge to `main`

### 🔧 Running Tests Locally




# 📚 Assignment 12 – Service-Oriented Library API

This project is a layered, testable, RESTful system for managing books in a library. It includes a domain model, in-memory repository, service layer, REST API, unit tests, integration tests, and OpenAPI documentation.

---

## ✅ Architecture Overview

### 1. **Domain Model**
- Defined in `/src/book.py`
- Represents a Book with ID, title, and checkout state.

### 2. **Repository Layer**
- Generic interface in `/repositories/base_repository.py`
- Specific interface for books: `/repositories/book_repository.py`
- In-memory implementation: `/repositories/inmemory/in_memory_book_repository.py`
- Placeholder for future database: `/repositories/database/database_book_repository.py`

### 3. **Factory Pattern**
- `/factories/repository_factory.py` selects the appropriate repository based on config.

### 4. **Service Layer**
- `/services/book_service.py` contains business logic like checkout, create, update.
- Includes exceptions like `BookNotFoundException`.

### 5. **API Layer** (Next Step)
- RESTful endpoints using FastAPI (upcoming).
- Sample endpoints:
  - `GET /api/books` - list all books
  - `POST /api/books` - create new book
  - `PUT /api/books/{id}` - update book
  - `POST /api/books/{id}/checkout` - check out book

### 6. **Testing**
- Unit tests in `/tests/`
  - Repository: `test_in_memory_book_repository.py`
  - Services: `tests/services/test_book_service.py`
- Integration API tests: `/tests/api/test_book_api.py` (next)

### 7. **Documentation**
- Mermaid class diagram in `/docs/class_diagram.md`
- Swagger UI auto-generated via FastAPI at `/docs`
- Optional OpenAPI export in `/docs/openapi_schema.json`

---

## ✅ Setup Instructions

### 📦 Requirements
- Python 3.10+
- FastAPI
- pytest

### 🔧 Run Unit Tests

```bash
pytest tests/





# 📘 Assignment 11 – Repository Pattern & Persistence Abstraction
This assignment builds on top of Assignment 10 by introducing a Repository Layer to cleanly separate persistence logic from business logic. The solution uses the Repository Pattern, an in-memory implementation, a factory-based abstraction, and is structured to allow future extension with other storage backends (e.g., database, file system).

## ✅ What's Implemented
📁 /repositories/ – Repository Interfaces
base_repository.py: A generic interface using TypeVar and Generic from typing. Avoids duplication of CRUD logic across entities.

book_repository.py: An entity-specific repository interface for Book, extending the generic base.

✨ Used generics to avoid duplication across entity repositories.

## 🧠 /repositories/inmemory/ – In-Memory Implementations
in_memory_book_repository.py: Implements BookRepository using a Python dictionary (HashMap style). Supports:

save()

find_by_id()

delete()

find_all()

✅ This implementation is useful for fast unit testing and local experimentation.

## 🏭 /factories/ – Factory Pattern Abstraction
repository_factory.py: Chooses the appropriate repository based on storage type (e.g., "MEMORY" or "DATABASE"). This makes the codebase loosely coupled and highly swappable.

🔧 Used the Factory Pattern for simplicity and easy plug-in of new storage mechanisms.

## 🔮 /repositories/database/ – Future-Proof Stub
database_book_repository.py: Stub implementation of a repository that will one day connect to a real database.

🧩 This shows how we plan to extend our system with additional storage backends.

## 🧪 /tests/ – Unit Tests for In-Memory Repo
test_in_memory_book_repository.py:

Tests saving, finding, deleting, and listing books using InMemoryBookRepository.

⚡ Ensures correctness and helps support test-driven development.
















# Assignment 10 – Creational Design Patterns in Library System

## 💻 Language: Python
I chose Python for its simplicity, readability, and support for rapid prototyping of design patterns.

## 🧠 Patterns Used

| Pattern | Purpose | File |
|--------|---------|------|
| Simple Factory | Centralized item creation | `simple_factory.py` |
| Factory Method | Interface + subclasses for Payment | `factory_method.py` |
| Abstract Factory | Multiple UI components (buttons) | `abstract_factory.py` |
| Builder | Step-by-step pizza creation | `builder.py` |
| Prototype | Clone book objects | `prototype.py` |
| Singleton | One database connection | `singleton.py` |

## 📁 Project Structure

```bash
/src               # Domain classes
/creational_patterns   # All 6 creational patterns
/tests             # Unit tests for each pattern
README.md
CHANGELOG.md
