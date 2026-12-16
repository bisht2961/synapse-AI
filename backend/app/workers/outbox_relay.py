import logging
import time

from app.db.ingestion import connect
from app.workers.celery_app import celery
from app.workers.index_document import MAX_ATTEMPTS, record_failure

logger = logging.getLogger(__name__)


def recover() -> None:
    with connect() as conn:
        jobs = conn.execute(
            """
            SELECT id, version_id, attempts FROM ingestion_jobs
            WHERE state IN ('PROCESSING', 'INDEXING') AND lease_until <= now()
                AND EXISTS (SELECT 1 FROM outbox_events o WHERE o.job_id = ingestion_jobs.id)
            LIMIT 50 FOR UPDATE SKIP LOCKED
            """
        ).fetchall()
        for job in jobs:
            delay = 0.0 if job["attempts"] < MAX_ATTEMPTS else None
            record_failure(conn, job["id"], job["version_id"], "Worker lease expired", delay)
        conn.execute(
            """
            UPDATE outbox_events o SET published_at = NULL
            FROM ingestion_jobs j
            WHERE o.job_id = j.id AND j.state = 'PENDING'
                AND o.published_at < now() - interval '15 minutes'
            """
        )


def publish_one() -> bool:
    with connect() as conn:
        event = conn.execute(
            """
            SELECT job_id, event_type FROM outbox_events
            WHERE published_at IS NULL AND available_at <= now()
            ORDER BY available_at LIMIT 1 FOR UPDATE SKIP LOCKED
            """
        ).fetchone()
        if event is None:
            return False
        celery.send_task(event["event_type"], args=[str(event["job_id"])], retry=False)
        conn.execute(
            "UPDATE outbox_events SET published_at = now() WHERE job_id = %s",
            (event["job_id"],),
        )
    return True


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            recover()
            for _ in range(50):
                if not publish_one():
                    break
        except ValueError:
            raise
        except Exception:
            logger.exception("Outbox relay iteration failed")
        time.sleep(2)


if __name__ == "__main__":
    main()
