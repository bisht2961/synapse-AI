import json
import logging
import os
import random
from io import BytesIO
from uuid import UUID, uuid4

import httpx
import psycopg

from app.db.ingestion import connect
from app.ingestion.pipeline import CHUNKING_VERSION, prepare_document
from app.providers.embeddings import EmbeddingError, PermanentEmbeddingError, embed
from app.providers.supabase_storage import StorageError, SupabaseStorage

BATCH_SIZE = 8
MAX_ATTEMPTS = 5
logger = logging.getLogger(__name__)


class LeaseLost(Exception):
    pass


def claim(job_id: UUID, token: UUID, *, via_broker: bool):
    with connect() as conn:
        job = conn.execute(
            """
            UPDATE ingestion_jobs SET state = 'PROCESSING', attempts = attempts + 1,
                lease_token = %s, lease_until = now() + interval '10 minutes'
            WHERE id = %s AND state = 'PENDING' AND attempts < %s
                AND (NOT %s OR EXISTS (
                    SELECT 1 FROM outbox_events o
                    WHERE o.job_id = ingestion_jobs.id AND o.available_at <= now()
                ))
            RETURNING ingestion_jobs.*
            """,
            (token, job_id, MAX_ATTEMPTS, via_broker),
        ).fetchone()
        if job is None:
            return None
        version = conn.execute(
            """
            UPDATE document_versions v SET state = 'PROCESSING'
            FROM documents d WHERE v.id = %s AND d.id = v.document_id
            RETURNING v.*, d.workspace_id, d.filename
            """,
            (job["version_id"],),
        ).fetchone()
        return job, version


def renew(conn, job_id: UUID, token: UUID) -> None:
    result = conn.execute(
        """
        UPDATE ingestion_jobs SET lease_until = now() + interval '10 minutes'
        WHERE id = %s AND lease_token = %s AND lease_until > now()
        """,
        (job_id, token),
    )
    if result.rowcount != 1:
        raise LeaseLost


def write_batch(conn, job_id, token, version_id, chunks, vectors) -> None:
    renew(conn, job_id, token)
    with conn.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO document_chunks (version_id, ordinal, page_number, text, embedding)
            VALUES (%s, %s, %s, %s, %s::vector)
            ON CONFLICT (version_id, ordinal) DO UPDATE SET
                page_number = excluded.page_number, text = excluded.text, embedding = excluded.embedding
            """,
            [(version_id, chunk.ordinal, chunk.page_number, chunk.text, json.dumps(vector))
             for chunk, vector in zip(chunks, vectors, strict=True)],
        )
    conn.execute(
        "UPDATE ingestion_jobs SET next_ordinal = %s WHERE id = %s",
        (chunks[-1].ordinal + 1, job_id),
    )


def finish(conn, job_id, token, version, count: int) -> None:
    renew(conn, job_id, token)
    conn.execute(
        "UPDATE document_versions SET state = 'READY', chunk_count = %s WHERE id = %s",
        (count, version["id"]),
    )
    conn.execute(
        """
        UPDATE documents SET active_version = %s
        WHERE id = %s AND (active_version IS NULL OR active_version < %s)
        """,
        (version["version"], version["document_id"], version["version"]),
    )
    conn.execute(
        """
        UPDATE ingestion_jobs SET state = 'READY', finished_at = now(),
            duration_ms = (extract(epoch FROM now() - created_at) * 1000)::bigint,
            lease_token = NULL, lease_until = NULL, error = NULL
        WHERE id = %s
        """,
        (job_id,),
    )


def record_failure(conn, job_id, version_id, error: str, retry_delay: float | None) -> None:
    state = "FAILED" if retry_delay is None else "PENDING"
    conn.execute(
        """
        UPDATE ingestion_jobs SET state = %s, error = %s, lease_token = NULL, lease_until = NULL,
            finished_at = CASE WHEN %s = 'FAILED' THEN now() END,
            duration_ms = CASE WHEN %s = 'FAILED'
                THEN (extract(epoch FROM now() - created_at) * 1000)::bigint END
        WHERE id = %s
        """,
        (state, error, state, state, job_id),
    )
    conn.execute("UPDATE document_versions SET state = %s WHERE id = %s", (state, version_id))
    if retry_delay is not None:
        conn.execute(
            """
            UPDATE outbox_events SET published_at = NULL, available_at = now() + make_interval(secs => %s)
            WHERE job_id = %s
            """,
            (retry_delay, job_id),
        )


def index(job_id, token, job, version, *, progress=None) -> None:
    if version["chunking_version"] != CHUNKING_VERSION:
        raise ValueError("This worker does not support the stored chunking strategy")
    with httpx.Client(timeout=30.0) as client:
        storage = SupabaseStorage(
            client, os.getenv("SUPABASE_URL", ""), os.getenv("SUPABASE_SECRET_KEY", ""),
            os.getenv("SUPABASE_STORAGE_BUCKET", "synapse-documents"),
        )
        content = storage.get_original(version["storage_key"])
        prepared = prepare_document(version["workspace_id"], version["filename"], BytesIO(content))
        if prepared.sha256 != version["sha256"]:
            raise ValueError("Stored original checksum does not match")
        count = len(prepared.chunks)
        if job["next_ordinal"] > count:
            raise ValueError("Stored checkpoint exceeds the parsed chunk count")
        with connect() as conn:
            renew(conn, job_id, token)
            conn.execute("UPDATE ingestion_jobs SET state = 'INDEXING' WHERE id = %s", (job_id,))
            conn.execute("UPDATE document_versions SET state = 'INDEXING' WHERE id = %s", (version["id"],))
        if progress:
            progress("INDEXING", job["next_ordinal"], count)
        for start in range(job["next_ordinal"], count, BATCH_SIZE):
            chunks = prepared.chunks[start:start + BATCH_SIZE]
            vectors = embed(client, [chunk.text for chunk in chunks],
                            version["embedding_model"], version["embedding_dimension"])
            with connect() as conn:
                write_batch(conn, job_id, token, version["id"], chunks, vectors)
            if progress:
                progress("INDEXING", start + len(chunks), count)
        with connect() as conn:
            finish(conn, job_id, token, version, count)
        if progress:
            progress("READY", count, count)


def index_document(job_id: str, *, retry: bool = True, progress=None) -> None:
    identifier, token = UUID(job_id), uuid4()
    claimed = claim(identifier, token, via_broker=retry)
    if claimed is None:
        return
    job, version = claimed
    try:
        if progress:
            progress("PROCESSING")
        index(identifier, token, job, version, progress=progress)
    except LeaseLost:
        return
    except (ValueError, PermanentEmbeddingError, StorageError, EmbeddingError, psycopg.Error) as error:
        permanent = isinstance(error, (ValueError, PermanentEmbeddingError)) or (
            isinstance(error, StorageError) and error.permanent
        )
        delay = None
        if retry and not permanent and job["attempts"] < MAX_ATTEMPTS:
            delay = 2 ** job["attempts"] + random.random()
        try:
            with connect() as conn:
                renew(conn, identifier, token)
                message = "Could not write the ingestion index" if isinstance(error, psycopg.Error) else str(error)
                record_failure(conn, identifier, version["id"], message, delay)
        except LeaseLost:
            return
        logger.warning("Ingestion job %s failed on attempt %s", identifier, job["attempts"])
        if progress:
            progress("FAILED" if delay is None else "PENDING")
