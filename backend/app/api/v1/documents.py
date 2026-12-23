import asyncio
import json
import logging
import os
from pathlib import PurePosixPath
from typing import Annotated
from uuid import UUID

import httpx
import psycopg
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, UploadFile
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.api.v1.ingestion import DocumentUpload, _validate_size
from app.db.ingestion import (
    RetryConflict, connect, delete_document_rows, enqueue, get_document_chunks, list_document_versions, may_upload, retry_latest,
)
from app.retrieval.dense import is_workspace_member
from app.ingestion.pipeline import StoredOriginal, store_original
from app.providers.embeddings import embedding_settings
from app.providers.supabase_storage import StorageError, SupabaseStorage
from app.workers.index_document import index_document

router = APIRouter(prefix="/api/v1/workspaces/{workspace_id}", tags=["documents"])
bearer = HTTPBearer(auto_error=False)
logger = logging.getLogger("uvicorn.error.documents")
TERMINAL_STATES = {"READY", "FAILED", "UNKNOWN"}


def authenticated_user(client: httpx.Client, credentials: HTTPAuthorizationCredentials | None) -> UUID:
    if credentials is None:
        raise HTTPException(401, "A Supabase access token is required", headers={"WWW-Authenticate": "Bearer"})
    project_url = os.getenv("SUPABASE_URL", "").rstrip("/")
    local_user_id = os.getenv("SYNAPSE_LOCAL_UPLOAD_USER_ID")
    if credentials.credentials == "local-test-token" and local_user_id:
        try:
            user_id = UUID(local_user_id)
        except ValueError:
            raise HTTPException(503, "Local upload user ID must be a UUID") from None
    else:
        try:
            response = client.get(
                f"{project_url}/auth/v1/user",
                headers={"apikey": os.getenv("SUPABASE_PUBLISHABLE_KEY") or os.getenv("SUPABASE_SECRET_KEY", ""),
                         "Authorization": f"Bearer {credentials.credentials}"},
            )
            if response.status_code in {401, 403}:
                raise HTTPException(401, "Invalid access token", headers={"WWW-Authenticate": "Bearer"})
            response.raise_for_status()
            user_id = UUID(response.json()["id"])
        except (httpx.HTTPError, httpx.InvalidURL, KeyError, TypeError, ValueError):
            raise HTTPException(503, "Could not verify access token") from None
    return user_id


def upload_document(
    workspace_id: UUID, file: UploadFile, credentials: HTTPAuthorizationCredentials | None,
    *, queue: bool,
) -> StoredOriginal | dict:
    if credentials is None:
        raise HTTPException(401, "A Supabase access token is required", headers={"WWW-Authenticate": "Bearer"})
    _validate_size(file)
    filename = PurePosixPath((file.filename or "").replace(chr(92), "/")).name
    if len(filename) > 255 or any(ord(character) < 32 for character in filename):
        raise HTTPException(422, "Invalid document filename")
    with httpx.Client(timeout=30.0) as client:
        try:
            project_url = os.getenv("SUPABASE_URL", "").rstrip("/")
            secret = os.getenv("SUPABASE_SECRET_KEY", "")
            storage = SupabaseStorage(
                client, project_url, secret, os.getenv("SUPABASE_STORAGE_BUCKET", "synapse-documents")
            )
            if queue:
                model, dimension = embedding_settings()
        except (ValueError, httpx.InvalidURL):
            raise HTTPException(503, "Ingestion configuration is invalid") from None

        user_id = authenticated_user(client, credentials)

        try:
            with connect() as conn:
                if not may_upload(conn, workspace_id, user_id):
                    raise HTTPException(403, "Workspace upload permission is required")
            with connect() as conn:
                # Keep deletion from removing an original before its version is committed.
                conn.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s, 0))",
                             (str(workspace_id),))
                try:
                    original = store_original(storage, workspace_id, filename, file.file)
                except ValueError as error:
                    raise HTTPException(422, str(error)) from error
                if not queue:
                    return original
                if not may_upload(conn, workspace_id, user_id, lock=True):
                    raise HTTPException(403, "Workspace upload permission is required")
                return enqueue(conn, original, model, dimension, publish=False)
        except (psycopg.Error, ValueError):
            raise HTTPException(503, "Ingestion database is unavailable") from None
        except StorageError as error:
            raise HTTPException(502, str(error)) from error


class DocumentVersion(BaseModel):
    document_id: UUID
    filename: str
    version_id: UUID
    version: int
    state: str
    size_bytes: int
    chunk_count: int | None


@router.get("/documents", summary="List all document versions in a workspace")
def list_documents(
    workspace_id: UUID,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> list[DocumentVersion]:
    """Return every ingestion state, ordered by filename and newest version first."""
    with httpx.Client(timeout=30.0) as client:
        user_id = authenticated_user(client, credentials)
    try:
        with connect() as conn:
            if not is_workspace_member(conn, workspace_id, user_id):
                raise HTTPException(403, "Workspace membership is required")
            return [DocumentVersion(**row) for row in list_document_versions(conn, workspace_id)]
    except (psycopg.Error, ValueError):
        raise HTTPException(503, "Ingestion database is unavailable") from None


@router.post("/documents", status_code=202, summary="Upload a document for background indexing")
def create_document(
    workspace_id: UUID, file: DocumentUpload, background_tasks: BackgroundTasks,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> dict:
    accepted = upload_document(workspace_id, file, credentials, queue=True)
    background_tasks.add_task(index_document, str(accepted["job_id"]), retry=False)
    return accepted


@router.post("/documents/stream", response_class=StreamingResponse,
             responses={200: {"content": {"text/event-stream": {}}}},
             summary="Upload a document and stream indexing progress")
async def stream_document(
    workspace_id: UUID, file: DocumentUpload,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> StreamingResponse:
    accepted = await run_in_threadpool(upload_document, workspace_id, file, credentials, queue=True)
    loop = asyncio.get_running_loop()
    updates = asyncio.Queue()
    finished = False

    def report(state, indexed=None, total=None):
        nonlocal finished
        if finished:
            return
        finished = state in TERMINAL_STATES
        data = {**accepted, "state": state}
        if total is not None:
            data.update(indexed_chunks=indexed, total_chunks=total)
        logger.log(
            logging.WARNING if state in {"FAILED", "UNKNOWN"} else logging.INFO,
            "Document indexing job_id=%s state=%s%s", accepted["job_id"], state,
            f" indexed_chunks={indexed} total_chunks={total}" if total is not None else "",
        )
        loop.call_soon_threadsafe(updates.put_nowait, data)

    def run():
        try:
            index_document(str(accepted["job_id"]), retry=False, progress=report)
        except Exception:
            logger.exception("Indexing interrupted for %s", accepted["job_id"])
        finally:
            # A lost lease or an unclaimed job has no confirmed terminal state.
            report("UNKNOWN")

    async def events():
        while True:
            try:
                data = await asyncio.wait_for(updates.get(), timeout=15)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
                continue
            yield f"data: {json.dumps(data, default=str)}\n\n"
            if data["state"] in TERMINAL_STATES:
                return

    report(accepted["state"])
    # Submit independently so a disconnected reader cannot cancel indexing.
    loop.run_in_executor(None, run)
    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/documents/{document_id}/chunks", summary="List indexed document chunks")
def list_document_chunks(
    workspace_id: UUID,
    document_id: UUID,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    version_id: UUID | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> dict:
    with httpx.Client(timeout=30.0) as client:
        user_id = authenticated_user(client, credentials)
    try:
        with connect() as conn:
            result = get_document_chunks(conn, workspace_id, document_id, user_id, version_id, offset, limit)
    except (psycopg.Error, ValueError):
        raise HTTPException(503, "Ingestion database is unavailable") from None
    if result is None:
        raise HTTPException(404, "Document version not found")
    return result


@router.post("/ingestion/originals", summary="Store an original document")
def upload_original(
    workspace_id: UUID, file: DocumentUpload,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> StoredOriginal:
    return upload_document(workspace_id, file, credentials, queue=False)


@router.post("/documents/{document_id}/retry", status_code=202, summary="Retry the latest failed upload")
def retry_document(
    workspace_id: UUID, document_id: UUID, background_tasks: BackgroundTasks,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> dict:
    with httpx.Client(timeout=30.0) as client:
        user_id = authenticated_user(client, credentials)
    try:
        with connect() as conn:
            if not may_upload(conn, workspace_id, user_id, lock=True):
                raise HTTPException(403, "Workspace upload permission is required")
            accepted = retry_latest(conn, workspace_id, document_id)
            if accepted is None:
                raise HTTPException(404, "Document version not found")
    except RetryConflict:
        raise HTTPException(409, "Only the latest failed upload can be retried") from None
    except (psycopg.Error, ValueError):
        raise HTTPException(503, "Ingestion database is unavailable") from None
    background_tasks.add_task(index_document, str(accepted["job_id"]), retry=False)
    return accepted


@router.delete("/documents/{document_id}", status_code=204, summary="Delete a document and all versions")
def delete_document(
    workspace_id: UUID, document_id: UUID,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    with httpx.Client(timeout=30.0) as client:
        user_id = authenticated_user(client, credentials)
        try:
            with connect() as conn:
                if not conn.execute(
                    """SELECT 1 FROM workspace_members WHERE workspace_id = %s AND user_id = %s
                       AND role IN ('owner', 'admin') FOR SHARE""", (workspace_id, user_id),
                ).fetchone():
                    raise HTTPException(403, "Workspace owner or admin permission is required")
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                             (str(workspace_id),))
                keys = delete_document_rows(conn, workspace_id, document_id)
                if keys is None:
                    raise HTTPException(404, "Document not found")
                if keys:
                    storage = SupabaseStorage(
                        client, os.getenv("SUPABASE_URL", ""), os.getenv("SUPABASE_SECRET_KEY", ""),
                        os.getenv("SUPABASE_STORAGE_BUCKET", "synapse-documents"),
                    )
                    storage.delete_originals(keys)
        except StorageError as error:
            raise HTTPException(502, str(error)) from error
        except (psycopg.Error, ValueError, httpx.InvalidURL):
            raise HTTPException(503, "Document deletion is unavailable") from None
