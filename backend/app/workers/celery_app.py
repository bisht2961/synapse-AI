import os

from celery import Celery
from dotenv import load_dotenv

from app.workers.index_document import index_document

load_dotenv()

celery = Celery(
    "synapse",
    broker=os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/1"),
)
celery.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_ignore_result=True,
    worker_prefetch_multiplier=1,
    task_time_limit=480,
    broker_transport_options={"visibility_timeout": 900},
)

celery.task(name="index_document")(index_document)
