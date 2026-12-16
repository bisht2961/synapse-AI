import uvicorn
from fastapi import FastAPI

from app.api.v1.documents import router as documents_router
from app.api.health import router as health_router
from app.api.v1.ingestion import router as ingestion_router
from app.api.v1.queries import router as queries_router
from app.api.v1.workspaces import router as workspaces_router

app = FastAPI(title="SynapseAI", version="0.1.0")
app.include_router(health_router)
app.include_router(ingestion_router)
app.include_router(workspaces_router)
app.include_router(documents_router)
app.include_router(queries_router)


if __name__ == '__main__':
    uvicorn.run(app, host="0.0.0.0", port=8000)
