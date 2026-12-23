from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import documents
from app.main import app
from app.providers.supabase_storage import StorageError


@pytest.mark.parametrize("allowed,found,exclusive,failure,status", [
    (False, False, False, False, 403),
    (True, False, False, False, 404),
    (True, True, False, False, 204),
    (True, True, True, False, 204),
    (True, True, True, True, 502),
])
def test_delete_document(monkeypatch, allowed, found, exclusive, failure, status):
    workspace, document, user = uuid4(), uuid4(), uuid4()
    url = f"/api/v1/workspaces/{workspace}/documents/{document}"
    monkeypatch.setenv("SYNAPSE_LOCAL_UPLOAD_USER_ID", str(user))
    db = MagicMock()
    monkeypatch.setattr(documents, "connect", lambda: db)
    execute = db.__enter__.return_value.execute
    execute.return_value.fetchone.side_effect = [allowed, found]
    execute.return_value.fetchall.return_value = [{"storage_key": "original"}] if exclusive else []
    storage = MagicMock()
    monkeypatch.setattr(documents, "SupabaseStorage", storage)
    remove = storage.return_value.delete_originals
    if failure:
        remove.side_effect = StorageError("unavailable")
    with TestClient(app) as client:
        assert client.delete(url).status_code == 401
        db.__enter__.assert_not_called()
        response = client.delete(url, headers={"Authorization": "Bearer local-test-token"})
    assert response.status_code == status
    assert execute.call_args_list[0].args[1] == (workspace, user)
    if allowed:
        assert execute.call_args_list[2].args[1] == (workspace, document)
    deletes = [call for call in execute.call_args_list if call.args[0].startswith("DELETE")]
    assert len(deletes) == int(found)
    if found:
        assert deletes[0].args[1] == (workspace, document)
    if exclusive:
        remove.assert_called_once_with(["original"])
    else:
        remove.assert_not_called()
    if failure:
        assert db.__exit__.call_args.args[0] is StorageError
    if status == 204:
        assert response.content == b""
