import json
from uuid import UUID


def is_workspace_member(conn, workspace_id: UUID, user_id: UUID) -> bool:
    return conn.execute(
        "SELECT 1 FROM workspace_members WHERE workspace_id = %s AND user_id = %s",
        (workspace_id, user_id),
    ).fetchone() is not None


def search_chunks(conn, workspace_id: UUID, user_id: UUID, vector: list[float],
                  model: str, dimension: int, limit: int, document_id: UUID | None = None) -> list[dict]:
    return conn.execute(
        """
        WITH candidates AS MATERIALIZED (
            SELECT c.document_id, c.version_id, c.ordinal, c.page_number, c.text,
                   d.filename, c.embedding
            FROM active_document_chunks c
            JOIN documents d ON d.id = c.document_id
            JOIN workspace_members m
              ON m.workspace_id = c.workspace_id AND m.user_id = %s
            WHERE c.workspace_id = %s
              AND (%s::uuid IS NULL OR c.document_id = %s::uuid)
              AND c.embedding_model = %s AND c.embedding_dimension = %s
              AND vector_dims(c.embedding) = %s
              AND vector_norm(c.embedding) > 0
        )
        SELECT document_id, version_id, ordinal, page_number, text, filename,
               1 - (embedding <=> %s::vector) AS score
        FROM candidates
        ORDER BY score DESC, document_id, ordinal
        LIMIT %s
        """,
        (user_id, workspace_id, document_id, document_id, model, dimension, dimension, json.dumps(vector), limit),
    ).fetchall()
