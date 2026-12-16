from typing import Annotated
from uuid import UUID

import httpx
import psycopg
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field, StringConstraints

from app.api.v1.documents import authenticated_user, bearer
from app.db.ingestion import connect
from app.providers.embeddings import EmbeddingError, embed, embedding_settings
from app.retrieval.dense import is_workspace_member, search_chunks

router = APIRouter(prefix="/api/v1/workspaces/{workspace_id}", tags=["queries"])


class QueryRequest(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    limit: int = Field(default=3, ge=1, le=10)


class Citation(BaseModel):
    id: int
    document_id: UUID
    version_id: UUID
    ordinal: int
    page_number: int | None
    filename: str
    text: str
    score: float


class QueryResponse(BaseModel):
    answer: str
    citations: list[Citation]
    abstained: bool


@router.post("/queries", response_model=QueryResponse, summary="Find and cite relevant document excerpts")
def query_workspace(
    workspace_id: UUID,
    request: QueryRequest,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> QueryResponse:
    with httpx.Client(timeout=30.0) as client:
        user_id = authenticated_user(client, credentials)
        try:
            with connect() as conn:
                if not is_workspace_member(conn, workspace_id, user_id):
                    raise HTTPException(404, "Workspace not found")
            model, dimension = embedding_settings()
        except (psycopg.Error, ValueError):
            raise HTTPException(503, "Query service is unavailable") from None
        try:
            vector, = embed(client, [request.question], model, dimension)
            if not any(vector):
                raise EmbeddingError("Query embedding has zero norm")
        except (EmbeddingError, httpx.InvalidURL):
            raise HTTPException(502, "Could not embed the question") from None

    try:
        with connect() as conn:
            conn.execute("SET LOCAL statement_timeout = '5s'")
            rows = search_chunks(conn, workspace_id, user_id, vector, model, dimension, request.limit)
    except (psycopg.Error, ValueError):
        raise HTTPException(503, "Document search is unavailable") from None

    citations = [Citation(id=i, **row) for i, row in enumerate(rows, start=1)]
    if not citations:
        return QueryResponse(answer="No indexed excerpts are available for this query.",
                             citations=[], abstained=True)
    answer = "\n\n".join(f"[{citation.id}] {citation.text}" for citation in citations)
    return QueryResponse(answer=answer, citations=citations, abstained=False)
