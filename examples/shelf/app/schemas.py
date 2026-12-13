"""Request and response models for the Shelf API."""

from pydantic import BaseModel, Field


class UserCreate(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    name: str = Field(min_length=1, max_length=100)


class UserOut(BaseModel):
    id: int
    email: str
    name: str
    is_admin: bool
    created_at: str


class UserCreated(UserOut):
    token: str


class CollectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""


class CollectionPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None


class CollectionOut(BaseModel):
    id: int
    name: str
    description: str
    item_count: int
    created_at: str
    updated_at: str


class ItemIn(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    title: str = Field(min_length=1, max_length=300)
    notes: str = ""
    word_count: int = Field(default=0, ge=0)


class ItemPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    notes: str | None = None


class ItemOut(BaseModel):
    id: int
    collection_id: int
    url: str
    title: str
    notes: str
    word_count: int
    read_minutes: int
    tags: list[str]
    read_at: str | None
    created_at: str
