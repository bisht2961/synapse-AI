from uuid import UUID

from fastapi import APIRouter

router = APIRouter(prefix="/api/v1/workspaces", tags=["workspaces"])

DEMO_WORKSPACE_ID = UUID("11111111-2222-4333-8444-555555555555")


@router.get("/demo", summary="Get the demo workspace ID")
def get_demo_workspace() -> dict[str, UUID]:
    """Return a fixed namespace for local ingestion testing."""
    return {"workspace_id": DEMO_WORKSPACE_ID}
