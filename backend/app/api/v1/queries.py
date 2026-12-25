import json
import re
from typing import Annotated
from uuid import UUID

import httpx
import psycopg
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field, StringConstraints

from app.api.v1.documents import authenticated_user, bearer
from app.db.ingestion import connect, list_document_versions
from app.providers.answers import GenerationError, generate_answer, stream_answer, validate_answer
from app.providers.embeddings import (
    EmbeddingAuthenticationError, EmbeddingError, embed, embedding_settings,
)
from app.retrieval.context import build_context
from app.retrieval.rerank import CANDIDATE_LIMIT, rerank
from app.retrieval.dense import is_workspace_member, search_chunks

router = APIRouter(prefix="/api/v1/workspaces/{workspace_id}", tags=["queries"])


# Match whole requests so questions about titles inside a document still use retrieval.
CATALOG_REQUEST = re.compile(
    r"(?:please )?(?:(?:give|show)(?: me)? |what are |list )?"
    r"(?:(?:a |the )?list of )?(?:all )?(?:the |my |our )?(?:uploaded )?"
    r"(?:(?:document |file )?(?:titles|names)|filenames|documents|files)"
    r"(?: in (?:this|the|my) workspace)?[.!?]*"
)


def named_document(question: str, versions: list[dict]) -> dict | None:
    """Resolve an unambiguous filename, ignoring separators and download suffixes."""
    words = " " + " ".join(re.findall(r"\w+", question.replace("_", " "))) + " "
    matches = {}
    for row in versions:
        stem = row["filename"].casefold().rsplit(".", 1)[0]
        stem = re.sub(r"\s*\(\d+\)$", "", stem)
        tokens = re.findall(r"\w+", stem.replace("_", " "))
        if not tokens or (len(tokens) == 1 and len(tokens[0]) < 4):
            continue
        if " " + " ".join(tokens) + " " in words:
            key = row["document_id"]
            if key not in matches or row["state"] == "READY":
                matches[key] = row
    return next(iter(matches.values())) if len(matches) == 1 else None


def catalog_answer(conn, workspace_id: UUID) -> "QueryResponse":
    versions = list_document_versions(conn, workspace_id)
    filenames = {row["document_id"]: row["filename"] for row in versions}
    answer = "No documents have been uploaded to this workspace."
    if filenames:
        answer = "Document filenames:\n" + "\n".join(f"- {name}" for name in filenames.values())
    return QueryResponse(answer=answer, citations=[], abstained=False)


class QueryRequest(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    limit: int = Field(default=3, ge=1, le=10)


class Citation(BaseModel):
    id: int
    document_id: UUID
    version_id: UUID
    ordinal: int
    end_ordinal: int | None = None
    page_number: int | None
    filename: str
    text: str
    score: float


class QueryResponse(BaseModel):
    answer: str
    citations: list[Citation]
    abstained: bool


def _prepare_query(
    workspace_id: UUID,
    request: QueryRequest,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> QueryResponse | list[Citation]:
    with httpx.Client(timeout=30.0) as client:
        user_id = authenticated_user(client, credentials)
        try:
            with connect() as conn:
                if not is_workspace_member(conn, workspace_id, user_id):
                    raise HTTPException(404, "Workspace not found")
                question = " ".join(request.question.casefold().split())
                if CATALOG_REQUEST.fullmatch(question):
                    return catalog_answer(conn, workspace_id)
                document = named_document(question, list_document_versions(conn, workspace_id))
                if document and document["state"] != "READY":
                    return QueryResponse(
                        answer=f'{document["filename"]} is not searchable yet '
                               f'(status: {document["state"]}).',
                        citations=[], abstained=True,
                    )
            model, dimension = embedding_settings()
        except (psycopg.Error, ValueError):
            raise HTTPException(503, "Query service is unavailable") from None
        try:
            vector, = embed(client, [request.question], model, dimension)
            if not any(vector):
                raise EmbeddingError("Query embedding has zero norm")
        except EmbeddingAuthenticationError as error:
            raise HTTPException(502, str(error)) from None
        except (EmbeddingError, httpx.InvalidURL):
            raise HTTPException(502, "Could not embed the question") from None

    try:
        with connect() as conn:
            conn.execute("SET LOCAL statement_timeout = '5s'")
            rows = search_chunks(conn, workspace_id, user_id, vector, model, dimension, CANDIDATE_LIMIT,
                                 document["document_id"] if document else None)
    except (psycopg.Error, ValueError):
        raise HTTPException(503, "Document search is unavailable") from None

    ranked = rerank(request.question, rows, CANDIDATE_LIMIT)
    rows = build_context(request.question, ranked, request.limit)
    citations = [Citation(id=i, **row) for i, row in enumerate(rows, start=1)]
    if not citations:
        return QueryResponse(answer="No indexed excerpts are available for this query.",
                             citations=[], abstained=True)
    return citations


def _result(answer: str | None, citations: list[Citation]) -> QueryResponse:
    if answer is None:
        return QueryResponse(answer="The indexed excerpts do not provide enough evidence to answer.",
                             citations=[], abstained=True)
    return QueryResponse(answer=answer, citations=citations, abstained=False)


@router.post("/queries", response_model=QueryResponse, summary="Answer a question with document citations")
def query_workspace(
    workspace_id: UUID,
    request: QueryRequest,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> QueryResponse:
    citations = _prepare_query(workspace_id, request, credentials)
    if isinstance(citations, QueryResponse):
        return citations
    try:
        with httpx.Client(timeout=30.0) as client:
            answer = generate_answer(client, request.question, [(c.filename, c.text) for c in citations])
    except GenerationError:
        raise HTTPException(502, "Could not generate a cited answer") from None
    return _result(answer, citations)


def _event(name: str, data: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"


async def _events(question: str, prepared: QueryResponse | list[Citation]):
    if isinstance(prepared, QueryResponse):
        yield _event("done", prepared.model_dump(mode="json"))
        return

    yield _event("citations", {"citations": [c.model_dump(mode="json") for c in prepared]})
    answer = ""
    sent = 0
    try:
        async for chunk in stream_answer(question, [(c.filename, c.text) for c in prepared]):
            answer += chunk
            # Hold back the provider's abstention marker even when split across chunks.
            if not sent and "ABSTAIN".startswith(answer.strip()):
                continue
            yield _event("delta", {"text": answer[sent:]})
            sent = len(answer)
        result = _result(validate_answer(answer, len(prepared)), prepared)
    except GenerationError:
        yield _event("error", {"detail": "Could not generate a cited answer"})
        return
    yield _event("done", result.model_dump(mode="json"))


@router.post("/queries/stream", response_class=StreamingResponse,
             responses={200: {"content": {"text/event-stream": {}}}},
             summary="Stream a cited answer as server-sent events")
def stream_query_workspace(
    workspace_id: UUID,
    request: QueryRequest,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> StreamingResponse:
    prepared = _prepare_query(workspace_id, request, credentials)
    return StreamingResponse(
        _events(request.question, prepared), media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
