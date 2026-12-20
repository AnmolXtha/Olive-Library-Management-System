from pydantic import BaseModel, computed_field


class Book(BaseModel):
    book_id: str
    title: str
    author: str = "Unknown"
    status: str = "available"
    category: str = "General"
    description: str = ""
    publication_year: int | None = None
    cover_url: str = ""
    added_at: str = ""

    def __init__(
        self,
        book_id: str | None = None,
        title: str | None = None,
        author: str = "Unknown",
        status: str = "available",
        category: str = "General",
        description: str = "",
        publication_year: int | None = None,
        cover_url: str = "",
        added_at: str = "",
        **data,
    ):
        if book_id is not None:
            data["book_id"] = book_id
        if title is not None:
            data["title"] = title
        data["author"] = author
        data["status"] = status
        data["category"] = category
        data["description"] = description
        data["publication_year"] = publication_year
        data["cover_url"] = cover_url
        data["added_at"] = added_at
        super().__init__(**data)

    @computed_field
    @property
    def checked_out(self) -> bool:
        return self.status == "checked_out"

    @computed_field
    @property
    def is_checked_out(self) -> bool:
        return self.status == "checked_out"

    def check_out(self) -> None:
        if self.status == "available":
            self.status = "checked_out"
        else:
            raise ValueError(f"{self.title} is already checked out.")

    def return_book(self) -> None:
        self.status = "available"
