from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.v1.ingestion import router as ingestion_router

app = FastAPI(title="SynapseAI", version="0.1.0")
app.include_router(health_router)
app.include_router(ingestion_router)
