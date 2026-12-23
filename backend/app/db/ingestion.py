import os
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row

from app.ingestion.pipeline import CHUNKING_VERSION, StoredOriginal


def connect():
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        raise ValueError("DATABASE_URL is required")
    return psycopg.connect(
        dsn.replace("postgresql+asyncpg://", "postgresql://", 1),
        row_factory=dict_row,
        connect_timeout=5,
        options="-c search_path=public,extensions",
    )


def list_document_versions(conn, workspace_id: UUID) -> list[dict]:
    return conn.execute(
        """
        SELECT d.id AS document_id, d.filename, v.id AS version_id,
               v.version, v.state, v.size_bytes, v.chunk_count
        FROM documents d
        JOIN document_versions v ON v.document_id = d.id
        WHERE d.workspace_id = %s
        ORDER BY d.filename, v.version DESC
        """,
        (workspace_id,),
    ).fetchall()


def may_upload(conn, workspace_id: UUID, user_id: UUID, *, lock: bool = False) -> bool:
    query = """
        SELECT 1 FROM workspace_members
        WHERE workspace_id = %s AND user_id = %s AND role IN ('owner', 'admin', 'editor')
    """
    if lock:
        query += " FOR SHARE"
    return conn.execute(query, (workspace_id, user_id)).fetchone() is not None


def enqueue(conn, original: StoredOriginal, model: str, dimension: int, *, publish: bool = True) -> dict:
    document = conn.execute(
        """
        INSERT INTO documents (id, workspace_id, filename, latest_version)
        VALUES (%s, %s, %s, 1)
        ON CONFLICT (workspace_id, filename)
        DO UPDATE SET latest_version = documents.latest_version + 1
        RETURNING id, latest_version
        """,
        (uuid4(), original.workspace_id, original.filename),
    ).fetchone()
    version_id, job_id = uuid4(), uuid4()
    conn.execute(
        """
        INSERT INTO document_versions (
            id, document_id, version, storage_key, sha256, size_bytes,
            chunking_version, embedding_model, embedding_dimension
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (version_id, document["id"], document["latest_version"], original.storage_key,
         original.sha256, original.size_bytes, CHUNKING_VERSION, model, dimension),
    )
    conn.execute("INSERT INTO ingestion_jobs (id, version_id) VALUES (%s, %s)", (job_id, version_id))
    if publish:
        conn.execute("INSERT INTO outbox_events (job_id) VALUES (%s)", (job_id,))
    return {
        "document_id": document["id"],
        "version_id": version_id,
        "job_id": job_id,
        "state": "PENDING",
    }


def get_document_chunks(conn, workspace_id, document_id, user_id, version_id, offset, limit):
    version = conn.execute(
        """
        SELECT v.id AS version_id, v.state, v.chunk_count
        FROM documents d
        JOIN workspace_members m ON m.workspace_id = d.workspace_id AND m.user_id = %s
        JOIN document_versions v ON v.document_id = d.id
        WHERE d.workspace_id = %s AND d.id = %s
            AND CASE WHEN %s::uuid IS NULL THEN v.version = d.latest_version ELSE v.id = %s END
        """,
        (user_id, workspace_id, document_id, version_id, version_id),
    ).fetchone()
    if version is None:
        return None
    chunks = []
    if version["state"] == "READY":
        chunks = conn.execute(
            """
            SELECT ordinal, page_number, text FROM document_chunks
            WHERE version_id = %s ORDER BY ordinal LIMIT %s OFFSET %s
            """,
            (version["version_id"], limit, offset),
        ).fetchall()
    return {"document_id": document_id, **version, "offset": offset, "limit": limit, "chunks": chunks}


class RetryConflict(Exception):
    """The latest version is ineligible for manual retry."""


def retry_latest(conn, workspace_id: UUID, document_id: UUID) -> dict | None:
    # Serialize with uploads and other retries before reading the latest version.
    document = conn.execute(
        "SELECT latest_version FROM documents WHERE workspace_id = %s AND id = %s FOR UPDATE",
        (workspace_id, document_id),
    ).fetchone()
    if document is None:
        return None
    version = conn.execute(
        "SELECT id, state FROM document_versions WHERE document_id = %s AND version = %s FOR UPDATE",
        (document_id, document["latest_version"]),
    ).fetchone()
    if version is None:
        return None
    if version["state"] != "FAILED":
        raise RetryConflict

    version_id = version["id"]
    # One job per version. Deleting the failed job also clears its outbox event.
    removed = conn.execute(
        "DELETE FROM ingestion_jobs WHERE version_id = %s AND state = 'FAILED' RETURNING id",
        (version_id,),
    ).fetchone()
    if removed is None:
        raise RetryConflict
    conn.execute("DELETE FROM document_chunks WHERE version_id = %s", (version_id,))
    conn.execute(
        "UPDATE document_versions SET state = 'PENDING', chunk_count = NULL WHERE id = %s",
        (version_id,),
    )
    job_id = uuid4()
    conn.execute("INSERT INTO ingestion_jobs (id, version_id) VALUES (%s, %s)", (job_id, version_id))
    return {"document_id": document_id, "version_id": version_id, "job_id": job_id, "state": "PENDING"}


def delete_document_rows(conn, workspace_id: UUID, document_id: UUID) -> list[str] | None:
    """Cascade through versions and jobs, returning only unreferenced original keys."""
    if not conn.execute(
        "SELECT id FROM documents WHERE workspace_id = %s AND id = %s FOR UPDATE",
        (workspace_id, document_id),
    ).fetchone():
        return None
    rows = conn.execute(
        """SELECT DISTINCT v.storage_key FROM document_versions v
           WHERE v.document_id = %s AND NOT EXISTS (
               SELECT 1 FROM document_versions other
               WHERE other.storage_key = v.storage_key AND other.document_id <> v.document_id
           )""", (document_id,),
    ).fetchall()
    conn.execute("DELETE FROM documents WHERE workspace_id = %s AND id = %s",
                 (workspace_id, document_id))
    return [row["storage_key"] for row in rows]
