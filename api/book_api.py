from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import List

from services.book_service import BookAlreadyCheckedOutException, BookNotFoundException, BookService
from factories.repository_factory import RepositoryFactory
from src.book import Book

# Request/response schemas
class BookRequest(BaseModel):
    book_id: str
    title: str
    author: str = "Unknown"

class BookUpdateRequest(BaseModel):
    title: str
    author: str = "Unknown"

# Instantiate service with in-memory repository
book_service = BookService(RepositoryFactory.get_book_repository("MEMORY"))
if not book_service.get_all_books():
    for book in (
        Book(book_id="B-001", title="The Midnight Library", author="Matt Haig"),
        Book(book_id="B-002", title="Atomic Habits", author="James Clear"),
        Book(book_id="B-003", title="The Creative Act", author="Rick Rubin"),
        Book(book_id="B-004", title="Tomorrow, and Tomorrow, and Tomorrow", author="Gabriel Zevin"),
    ):
        book_service.create_book(book)

router = APIRouter(prefix="/api/books", tags=["Books"])

@router.get("/", response_model=List[Book])
def get_all_books():
    return book_service.get_all_books()

@router.post("/", response_model=Book)
def create_book(book: BookRequest):
    return book_service.create_book(Book(book_id=book.book_id, title=book.title, author=book.author))

@router.put("/{book_id}", response_model=Book)
def update_book(book_id: str, request: BookUpdateRequest):
    try:
        return book_service.update_book(book_id, request.title, request.author)
    except (ValueError, BookNotFoundException) as e:
        raise HTTPException(status_code=404, detail=str(e))

@router.post("/{book_id}/checkout", response_model=Book)
def checkout_book(book_id: str):
    try:
        return book_service.checkout_book(book_id)
    except (BookNotFoundException, BookAlreadyCheckedOutException, ValueError) as e:
        status_code = 404 if isinstance(e, BookNotFoundException) else 400
        raise HTTPException(status_code=status_code, detail=str(e))


@router.post("/{book_id}/return", response_model=Book)
def return_book(book_id: str):
    try:
        return book_service.return_book(book_id)
    except BookNotFoundException as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.delete("/{book_id}")
def delete_book(book_id: str):
    try:
        book_service.delete_book(book_id)
        return {"deleted": book_id}
    except BookNotFoundException as e:
        raise HTTPException(status_code=404, detail=str(e))
