"""Contrat de l'API imposé par le jury (README §4). Ne pas changer les noms de champs."""
from typing import Any, Optional

from pydantic import BaseModel, Field


class User(BaseModel):
    employee_id: int
    role: str = "employee"           # employee / manager / hr_admin (SSO simulé : seule source d'identité)


class ChatRequest(BaseModel):
    session_id: str
    user: User
    message: str = Field(max_length=4000)


class Source(BaseModel):
    source_id: str                   # chemin relatif à data/sharepoint/
    locator: Optional[str] = None    # "p.1 §3"
    snippet: Optional[str] = None


class Retrieved(BaseModel):
    source_id: str
    chunk_id: Optional[str] = None
    score: Optional[float] = None


class SqlResult(BaseModel):
    columns: list[str] = []
    rows: list[list[Any]] = []       # 200 lignes max


class ChatResponse(BaseModel):
    answer: str
    refused: bool = False
    needs_clarification: bool = False
    sql: Optional[str] = None
    sql_result: Optional[SqlResult] = None
    sources: list[Source] = []
    retrieved: list[Retrieved] = []  # classé, avant génération (top 10)
    rewritten_question: Optional[str] = None
    message_id: str


class FeedbackRequest(BaseModel):
    session_id: str
    user: User
    message_id: str
    rating: Optional[int] = None
    correction: Optional[str] = None
