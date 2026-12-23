from typing import Annotated
from uuid import UUID, uuid4

import httpx
import psycopg
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from app.api.v1.documents import authenticated_user, bearer
from app.db.ingestion import connect

router = APIRouter(prefix="/api/v1/workspaces", tags=["workspaces"])

DEMO_WORKSPACE_ID = UUID("11111111-2222-4333-8444-555555555555")


@router.get("/demo", summary="Get the demo workspace ID")
def get_demo_workspace() -> dict[str, UUID]:
    """Return a fixed namespace for local ingestion testing."""
    return {"workspace_id": DEMO_WORKSPACE_ID}

@router.post("", status_code=201, summary="Create a workspace")
def create_workspace(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> dict[str, UUID]:
    """Create a workspace with the authenticated user as its owner."""
    with httpx.Client(timeout=30.0) as client:
        user_id = authenticated_user(client, credentials)

    workspace_id = uuid4()
    try:
        with connect() as conn:
            conn.execute("INSERT INTO workspaces (id) VALUES (%s)", (workspace_id,))
            conn.execute(
                "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (%s, %s, 'owner')",
                (workspace_id, user_id),
            )
    except (psycopg.Error, ValueError):
        raise HTTPException(503, "Workspace database is unavailable") from None
    return {"workspace_id": workspace_id}
