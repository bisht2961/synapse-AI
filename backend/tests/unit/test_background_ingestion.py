import json
from contextlib import contextmanager
from hashlib import sha256
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.v1 import documents
from app.ingestion.pipeline import CHUNKING_VERSION
from app.main import app
from app.workers import index_document as worker

WORKSPACE_ID = UUID("11111111-2222-4333-8444-555555555555")
DOCUMENTS_URL = f"/api/v1/workspaces/{WORKSPACE_ID}/documents"


@pytest.mark.parametrize(("allowed", "status"), [(False, 403), (True, 202)])
def test_document_upload_checks_membership_and_commits_before_acceptance(monkeypatch, allowed, status):
    user_id = uuid4()
    ids = {name: uuid4() for name in ("document_id", "version_id", "job_id")}
    events = []

    def request_handler(request):
        if request.url.path == "/auth/v1/user":
            assert request.headers["authorization"] == "Bearer user-token"
            return httpx.Response(200, json={"id": str(user_id)})
        events.append("stored")
        assert request.content == b"hello"
        return httpx.Response(200)

    client_factory = httpx.Client
    with TestClient(app) as api:
        monkeypatch.setattr(documents.httpx, "Client", lambda **kwargs: client_factory(
            transport=httpx.MockTransport(request_handler), **kwargs,
        ))
        monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
        monkeypatch.setenv("SUPABASE_SECRET_KEY", "sb_secret_test")

        @contextmanager
        def connect():
            yield Mock()
            events.append("commit")

        def may_upload(conn, workspace, user, *, lock=False):
            events.append("locked membership" if lock else "membership")
            assert (workspace, user) == (WORKSPACE_ID, user_id)
            return allowed

        def enqueue(conn, original, model, dimension, *, publish):
            assert publish is False
            events.append("queued")
            return {**ids, "state": "PENDING"}

        monkeypatch.setattr(documents, "connect", connect)
        monkeypatch.setattr(documents, "may_upload", may_upload)
        monkeypatch.setattr(documents, "enqueue", enqueue)
        def index_document(job_id, *, retry):
            assert job_id == str(ids["job_id"])
            assert retry is False
            events.append("indexed")

        monkeypatch.setattr(documents, "index_document", index_document)
        response = api.post(
            DOCUMENTS_URL, headers={"Authorization": "Bearer user-token"},
            files={"file": ("notes.txt", b"hello")},
        )

    assert response.status_code == status
    if allowed:
        assert events == ["membership", "commit", "stored", "locked membership", "queued", "commit", "indexed"]
        assert response.json() == {**{key: str(value) for key, value in ids.items()}, "state": "PENDING"}
    else:
        assert events == ["membership"]


@pytest.mark.parametrize("terminal", ["READY", "FAILED", "UNKNOWN"])
def test_stream_upload(monkeypatch, terminal, caplog):
    caplog.set_level("INFO", logger=documents.logger.name)
    accepted = {"job_id": uuid4(), "document_id": uuid4(), "version_id": uuid4(), "state": "PENDING"}
    monkeypatch.setattr(documents, "upload_document", Mock(return_value=accepted))

    def run(job_id, *, retry, progress):
        assert job_id == str(accepted["job_id"]) and retry is False
        progress("PROCESSING")
        progress("INDEXING", 8, 10)
        if terminal != "UNKNOWN":
            progress(terminal)

    monkeypatch.setattr(documents, "index_document", run)
    with TestClient(app) as api:
        response = api.post(DOCUMENTS_URL + "/stream", files={"file": ("notes.txt", b"hello")})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: ")]
    assert [event["state"] for event in events] == ["PENDING", "PROCESSING", "INDEXING", terminal]
    assert events[2]["indexed_chunks"] == 8 and events[2]["total_chunks"] == 10
    assert all(event["job_id"] == str(accepted["job_id"]) for event in events)
    prefix = f"Document indexing job_id={accepted['job_id']} state="
    assert [message for message in caplog.messages if message.startswith(prefix)] == [
        prefix + "PENDING", prefix + "PROCESSING",
        prefix + "INDEXING indexed_chunks=8 total_chunks=10", prefix + terminal,
    ]


def test_stream_requires_authentication():
    with TestClient(app) as api:
        response = api.post(DOCUMENTS_URL + "/stream", files={"file": ("notes.txt", b"hello")})
    assert response.status_code == 401


def test_worker_resumes_at_checkpoint(monkeypatch):
    content = b" ".join(f"word{index}".encode() for index in range(300))
    storage = Mock()
    storage.get_original.return_value = content
    monkeypatch.setattr(worker, "SupabaseStorage", lambda *args: storage)
    conn = Mock()
    conn.execute.return_value.rowcount = 1

    @contextmanager
    def connect():
        yield conn

    monkeypatch.setattr(worker, "connect", connect)
    embed = Mock(return_value=[[0.1, 0.2]])
    monkeypatch.setattr(worker, "embed", embed)
    checkpoint = Mock()
    finish = Mock()
    monkeypatch.setattr(worker, "write_batch", checkpoint)
    monkeypatch.setattr(worker, "finish", finish)
    job_id, token = uuid4(), uuid4()
    version = {
        "id": uuid4(), "workspace_id": WORKSPACE_ID, "filename": "notes.txt",
        "storage_key": "example", "sha256": sha256(content).hexdigest(),
        "chunking_version": CHUNKING_VERSION, "embedding_model": "example",
        "embedding_dimension": 2,
    }

    updates = []
    worker.index(job_id, token, {"next_ordinal": 1}, version, progress=lambda *args: updates.append(args))
    assert updates == [("INDEXING", 1, 2), ("INDEXING", 2, 2), ("READY", 2, 2)]

    embed.assert_called_once()
    assert embed.call_args.args[1][0].startswith("word210 ")
    checkpoint.assert_called_once()
    assert [chunk.ordinal for chunk in checkpoint.call_args.args[4]] == [1]
    finish.assert_called_once_with(conn, job_id, token, version, 2)


@pytest.mark.parametrize(("state", "status"), [("READY", 200), ("INDEXING", 200), (None, 404)])
def test_list_document_chunks(monkeypatch, state, status):
    user_id, document_id, version_id = uuid4(), uuid4(), uuid4()
    monkeypatch.setenv("SYNAPSE_LOCAL_UPLOAD_USER_ID", str(user_id))
    conn = Mock()
    version = {"version_id": version_id, "state": state, "chunk_count": 3 if state == "READY" else None}
    conn.execute.return_value.fetchone.return_value = version if state else None
    chunk = {"ordinal": 1, "page_number": None, "text": "Example chunk"}
    conn.execute.return_value.fetchall.return_value = [chunk]

    @contextmanager
    def connect():
        yield conn

    monkeypatch.setattr(documents, "connect", connect)
    with TestClient(app) as api:
        response = api.get(
            f"{DOCUMENTS_URL}/{document_id}/chunks",
            params={"version_id": str(version_id), "offset": 1, "limit": 1},
            headers={"Authorization": "Bearer local-test-token"},
        )

    assert response.status_code == status
    assert conn.execute.call_args_list[0].args[1] == (user_id, WORKSPACE_ID, document_id, version_id, version_id)
    if state:
        assert response.json()["state"] == state
        assert response.json()["chunks"] == ([chunk] if state == "READY" else [])
    assert conn.execute.call_count == (2 if state == "READY" else 1)


@pytest.mark.parametrize("status", [202, 403, 404, 409])
def test_retry_latest_upload(monkeypatch, status):
    document_id, version_id, user_id = uuid4(), uuid4(), uuid4()
    conn = Mock()
    events = []

    @contextmanager
    def connect():
        yield conn
        events.append("commit")

    rows = iter([
        {"latest_version": 2} if status != 404 else None,
        {"id": version_id, "state": "PENDING" if status == 409 else "FAILED"},
        {"id": uuid4()},
    ])
    conn.execute.return_value.fetchone.side_effect = rows
    permission = Mock(return_value=status != 403)
    monkeypatch.setattr(documents, "connect", connect)
    monkeypatch.setattr(documents, "may_upload", permission)
    monkeypatch.setenv("SYNAPSE_LOCAL_UPLOAD_USER_ID", str(user_id))
    monkeypatch.setattr(documents, "index_document", lambda job, retry: events.append((job, retry)))
    with TestClient(app) as api:
        response = api.post(
            f"{DOCUMENTS_URL}/{document_id}/retry",
            headers={"Authorization": "Bearer local-test-token"},
        )
    assert response.status_code == status
    permission.assert_called_once_with(conn, WORKSPACE_ID, user_id, lock=True)
    if status == 202:
        body = response.json()
        assert body["version_id"] == str(version_id)
        assert body["state"] == "PENDING"
        assert events == ["commit", (body["job_id"], False)]
        conn.execute.assert_any_call("DELETE FROM document_chunks WHERE version_id = %s", (version_id,))
    else:
        assert events == []
        assert all(call.args[0].startswith("SELECT") for call in conn.execute.call_args_list)
