from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient

from app.api.v1 import documents
from app.main import app


def test_list_documents(monkeypatch):
    workspace, user, document = uuid4(), uuid4(), uuid4()
    url = f"/api/v1/workspaces/{workspace}/documents"
    monkeypatch.setenv("SYNAPSE_LOCAL_UPLOAD_USER_ID", str(user))
    conn = MagicMock()
    monkeypatch.setattr(documents, "connect", lambda: conn)
    cursor = conn.__enter__.return_value.execute
    rows = [
        dict(document_id=str(document), filename="notes.txt", version_id=str(uuid4()),
             version=version, state=state, size_bytes=42, chunk_count=None)
        for version, state in [(2, "PENDING"), (1, "FAILED")]
    ]
    cursor.return_value.fetchall.return_value = rows
    with TestClient(app) as client:
        assert client.get(url).status_code == 401
        client.headers["Authorization"] = "Bearer local-test-token"
        cursor.return_value.fetchone.return_value = None
        assert client.get(url).status_code == 403
        cursor.return_value.fetchall.assert_not_called()
        assert cursor.call_args.args[1] == (workspace, user)

        cursor.return_value.fetchone.return_value = (1,)
        assert client.get(url).json() == rows
        assert cursor.call_args.args[1] == (workspace,)
        cursor.return_value.fetchall.return_value = []
        assert client.get(url).json() == []
