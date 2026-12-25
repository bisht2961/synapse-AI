import json
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.v1 import queries
from app.providers.answers import CHAT_URL
from app.providers.embeddings import embed


@pytest.fixture
def query(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    monkeypatch.setenv("LLM_MODEL", "test/model")
    monkeypatch.setattr(queries, "authenticated_user", lambda *_: uuid4())
    monkeypatch.setattr(queries, "connect", MagicMock())
    monkeypatch.setattr(queries, "is_workspace_member", lambda *_: True)
    monkeypatch.setattr(queries, "embed", lambda *_: [[1.0]])
    monkeypatch.setattr(queries, "list_document_versions", lambda *_: [])
    rows = [dict(document_id=uuid4(), version_id=uuid4(), ordinal=0,
                 page_number=1, filename="guide.pdf", text="Use Restart.", score=0.8)]
    monkeypatch.setattr(queries, "search_chunks", lambda *_: rows)

    def run(content, status=200):
        def post(client, url, *, headers, json):
            assert rows and url == CHAT_URL
            assert headers["Authorization"] == "Bearer test"
            assert json["model"] == "test/model"
            assert "guide.pdf" in json["messages"][1]["content"]
            assert "Use Restart." in json["messages"][1]["content"]
            choice = {"message": {"content": content}, "finish_reason": "stop"}
            return httpx.Response(status, request=httpx.Request("POST", url),
                                  json={"choices": [choice]})

        monkeypatch.setattr(httpx.Client, "post", post)
        return queries.query_workspace(uuid4(), queries.QueryRequest(question="List the titles in guide.pdf"), None)

    return run, rows


def test_expired_embedding_key(query, monkeypatch):
    run, _ = query
    monkeypatch.setattr(queries, "embed", embed)
    monkeypatch.setattr(httpx.Client, "post", MagicMock(return_value=httpx.Response(
        401, json={"error": {"message": "API key expired."}}
    )))
    with pytest.raises(HTTPException) as error:
        queries.query_workspace(uuid4(), queries.QueryRequest(question="How?"), None)
    assert error.value.status_code == 502
    assert error.value.detail == "OpenRouter rejected OPENROUTER_API_KEY (HTTP 401)"


@pytest.mark.parametrize("question", [
    "give me the list of the titles.", "List all document titles", "What are the filenames?",
])
def test_catalog(query, monkeypatch, question):
    rows = [dict(document_id=uuid4(), filename=f"{i}.pdf") for i in range(4)]
    catalog = MagicMock(return_value=[rows[0], *rows])
    monkeypatch.setattr(queries, "list_document_versions", catalog)
    monkeypatch.setattr(queries, "embed", MagicMock(side_effect=AssertionError))
    workspace = uuid4()
    request = queries.QueryRequest(question=question, limit=3)
    result = queries.query_workspace(workspace, request, None)
    assert catalog.call_args.args[1] == workspace
    assert result.answer.splitlines()[1:] == [f"- {i}.pdf" for i in range(4)]
    assert not result.abstained and not result.citations


def test_catalog_membership_and_empty_workspace(query, monkeypatch):
    catalog = MagicMock(return_value=[])
    monkeypatch.setattr(queries, "list_document_versions", catalog)
    request = queries.QueryRequest(question="List documents")
    assert "No documents" in queries.query_workspace(uuid4(), request, None).answer
    monkeypatch.setattr(queries, "is_workspace_member", lambda *_: False)
    with pytest.raises(HTTPException) as error:
        queries.query_workspace(uuid4(), request, None)
    assert error.value.status_code == 404
    catalog.assert_called_once()


def test_generated_answer(query):
    run, _ = query
    result = run("Click Restart [1].")
    assert result.answer == "Click Restart [1]."
    assert not result.abstained and result.citations[0].id == 1


def test_abstention(query):
    run, rows = query
    assert run("ABSTAIN").abstained
    rows.clear()
    assert run(None).abstained


@pytest.mark.parametrize("content,status", [
    ("No sources", 200), ("Unknown [1] [2]", 200), (None, 200), ("Busy", 429),
])
def test_generation_failure(query, content, status):
    run, _ = query
    with pytest.raises(HTTPException) as error:
        run(content, status)
    assert error.value.status_code == 502


def test_named_book(query, monkeypatch):
    book = dict(filename="the-brothers-karamazov(1).PDF", document_id=uuid4(), state="INDEXING")
    monkeypatch.setattr(queries, "list_document_versions", lambda *_: [book])
    search = MagicMock(return_value=[])
    monkeypatch.setattr(queries, "search_chunks", search)
    request = queries.QueryRequest(question="Give me summary of the-brothers-karamazov.")
    result = queries.query_workspace(uuid4(), request, None)
    assert result.abstained and "INDEXING" in result.answer
    search.assert_not_called()
    book["state"] = "READY"
    queries.query_workspace(uuid4(), request, None)
    assert search.call_args.args[-1] == book["document_id"]


@pytest.fixture
def stream_query(query, monkeypatch):
    app = FastAPI()
    app.include_router(queries.router)

    def run(parts=(), complete=True, question="How to restart?"):
        def upstream(request):
            assert json.loads(request.content)["stream"] is True
            events = [": keepalive"]
            for part in parts:
                choice = {"delta": {"content": part}, "finish_reason": None}
                events.append("data: " + json.dumps({"choices": [choice]}))
            events.append('data: {"choices":[{"delta":{},"finish_reason":"stop"}]}')
            if complete:
                events.append("data: [DONE]")
            return httpx.Response(200, text="\n\n".join(events))

        client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
        response = TestClient(app).post(f"/api/v1/workspaces/{uuid4()}/queries/stream",
                                        json={"question": question})
        if response.status_code != 200:
            return response.status_code
        assert response.headers["content-type"].startswith("text/event-stream")
        return [(name[7:], json.loads(data[6:])) for name, data in
                (frame.splitlines() for frame in response.text.strip().split("\n\n"))]

    return run


def test_stream_answer(stream_query):
    events = stream_query(["Use Restart.\n", "[1]"])
    assert [name for name, _ in events] == ["citations", "delta", "delta", "done"]
    result = events[-1][1]
    assert events[0][1]["citations"] == result["citations"]
    assert result["answer"] == "".join(data["text"] for _, data in events[1:3])
    assert not result["abstained"]


def test_stream_abstention(stream_query):
    events = stream_query(["ABS", "TAIN"])
    assert [name for name, _ in events] == ["citations", "done"]
    assert events[-1][1]["abstained"] and not events[-1][1]["citations"]


@pytest.mark.parametrize("text, complete", [("Bad [2]", True), ("Missing", True), ("OK [1]", False)])
def test_stream_error(stream_query, text, complete):
    events = stream_query([text], complete)
    assert [name for name, _ in events] == ["citations", "delta", "error"]


def test_stream_shortcuts(stream_query, query, monkeypatch):
    query[1].clear()
    assert stream_query()[0][1]["abstained"]
    assert stream_query(question="List files")[0][0] == "done"
    monkeypatch.setattr(queries, "is_workspace_member", lambda *_: False)
    assert stream_query() == 404


def test_rerank_before_citation_numbering(query, monkeypatch):
    _, rows = query
    rows.append(dict(rows[0], ordinal=1, text="More relevant", score=0.4))
    search = MagicMock(return_value=rows)
    monkeypatch.setattr(queries, "search_chunks", search)
    model = MagicMock()
    model.rerank.return_value = [-2.0, 3.0]
    monkeypatch.setattr("app.retrieval.rerank._load_model", lambda: model)
    result = queries._prepare_query(uuid4(), queries.QueryRequest(question="How?", limit=1), None)
    assert search.call_args.args[6] > 1
    assert model.rerank.call_args.args == ("How?", ["Use Restart.", "More relevant"])
    assert [(c.id, c.ordinal, c.score) for c in result] == [(1, 1, 0.4)]


@pytest.mark.parametrize("scores", [[1, 1], [1], [float("nan"), 1], RuntimeError("offline")])
def test_dense_order_for_ties_or_failure(monkeypatch, scores):
    model = MagicMock()
    model.rerank.side_effect = [scores]
    monkeypatch.setattr("app.retrieval.rerank._load_model", lambda: model)
    rows = [{"text": "first"}, {"text": "second"}]
    assert queries.rerank("Question", rows, 1) == rows[:1]
