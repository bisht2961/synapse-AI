import os
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import APIRouter, File, HTTPException, UploadFile

from app.ingestion.pipeline import (
    MAX_UPLOAD_BYTES,
    PreparedDocument,
    StoredOriginal,
    prepare_document,
    store_original,
)
from app.providers.supabase_storage import StorageError, SupabaseStorage

router = APIRouter(
    prefix="/api/v1/workspaces/{workspace_id}/ingestion",
    tags=["ingestion"],
    responses={413: {"description": "File exceeds 6 MB"}},
)

DocumentUpload = Annotated[UploadFile, File(description="PDF or UTF-8 text file up to 6 MB")]


def _validate_size(file: UploadFile) -> None:
    if file.size is not None and file.size > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="The document exceeds the 6 MB upload limit")


@router.post("/preview", summary="Preview document chunks")
def preview_document(workspace_id: UUID, file: DocumentUpload) -> PreparedDocument:
    _validate_size(file)
    try:
        return prepare_document(workspace_id, file.filename or "", file.file)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post(
    "/originals",
    summary="Store an original document",
    responses={
        502: {"description": "Supabase Storage upload failed"},
        503: {"description": "Supabase Storage configuration is missing or invalid"},
    },
)
def upload_original(workspace_id: UUID, file: DocumentUpload) -> StoredOriginal:
    _validate_size(file)
    with httpx.Client(timeout=30.0) as client:
        try:
            storage = SupabaseStorage(
                client,
                os.environ.get("SUPABASE_URL", ""),
                os.environ.get("SUPABASE_SECRET_KEY", ""),
                os.environ.get("SUPABASE_STORAGE_BUCKET", "synapse-documents"),
            )
        except (ValueError, httpx.InvalidURL) as error:
            raise HTTPException(status_code=503, detail="Supabase Storage is not configured correctly") from error

        try:
            return store_original(storage, workspace_id, file.filename or "", file.file)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except StorageError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
