from unittest.mock import MagicMock
from uuid import UUID, uuid4

import psycopg
from fastapi.testclient import TestClient

from app.api.v1 import workspaces
from app.main import app


def test_create_workspace(monkeypatch):
    user = uuid4()
    monkeypatch.setenv("SYNAPSE_LOCAL_UPLOAD_USER_ID", str(user))
    connect = MagicMock()
    monkeypatch.setattr(workspaces, "connect", connect)
    transaction = connect.return_value
    execute = transaction.__enter__.return_value.execute
    url = "/api/v1/workspaces"
    with TestClient(app) as client:
        assert client.post(url).status_code == 401
        connect.assert_not_called()
        client.headers["Authorization"] = "Bearer local-test-token"
        response = client.post(url)
        assert response.status_code == 201
        workspace = UUID(response.json()["workspace_id"])
        assert workspace.version == 4
        first, second = execute.call_args_list
        assert first.args[1] == (workspace,)
        assert second.args[1] == (workspace, user)
        assert "'owner'" in second.args[0]
        transaction.__exit__.assert_called_once_with(None, None, None)

        execute.side_effect = [None, psycopg.Error("private details")]
        response = client.post(url)
        assert response.status_code == 503
        assert "private details" not in response.text
        assert transaction.__exit__.call_args.args[0] is psycopg.Error
