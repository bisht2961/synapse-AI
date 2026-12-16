from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, HTTPException, UploadFile

from app.ingestion.pipeline import (
    MAX_UPLOAD_BYTES,
    PreparedDocument,
    prepare_document,
)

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
