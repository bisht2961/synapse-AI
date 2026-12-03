from hashlib import sha256
from io import BytesIO
from uuid import UUID

import httpx
import pytest

from app.ingestion.pipeline import MAX_UPLOAD_BYTES, store_original
from app.providers.supabase_storage import StorageError, SupabaseStorage

WORKSPACE_ID = UUID("11111111-2222-4333-8444-555555555555")


def test_upload_uses_workspace_and_content_addressed_key():
    content = b"hello"
    expected = f"workspaces/{WORKSPACE_ID}/originals/{sha256(content).hexdigest()}.txt"

    def upload(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == f"/storage/v1/object/synapse-documents/{expected}"
        assert request.headers["apikey"] == "sb_secret_test"
        assert request.headers["x-upsert"] == "true"
        assert request.headers["content-type"] == "text/plain"
        assert request.content == content
        return httpx.Response(200)

    with httpx.Client(transport=httpx.MockTransport(upload)) as client:
        storage = SupabaseStorage(client, "https://example.supabase.co", "sb_secret_test", "synapse-documents")
        first = store_original(storage, WORKSPACE_ID, "notes.TXT", BytesIO(content))
        retry = store_original(storage, WORKSPACE_ID, "renamed.txt", BytesIO(content))

    assert first.storage_key == retry.storage_key == expected
    assert first.size_bytes == len(content)


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("notes.exe", b"hello"),
        ("notes.txt", b""),
        ("notes.txt", b"\xff"),
        ("notes.pdf", b"wrong header"),
        ("notes.txt", b"x" * (MAX_UPLOAD_BYTES + 1)),
    ],
)
def test_invalid_files_never_reach_storage(filename, content):
    def unexpected_upload(request: httpx.Request) -> httpx.Response:
        pytest.fail("Invalid input reached object storage")

    with httpx.Client(transport=httpx.MockTransport(unexpected_upload)) as client:
        storage = SupabaseStorage(client, "https://example.supabase.co", "sb_secret_test", "synapse-documents")
        with pytest.raises(ValueError):
            store_original(storage, WORKSPACE_ID, filename, BytesIO(content))


def test_storage_error_does_not_expose_response_body():
    transport = httpx.MockTransport(lambda request: httpx.Response(403, text="internal details"))
    with httpx.Client(transport=transport) as client:
        storage = SupabaseStorage(client, "https://example.supabase.co", "sb_secret_test", "synapse-documents")
        with pytest.raises(StorageError, match=r"\(HTTP 403\)$"):
            store_original(storage, WORKSPACE_ID, "notes.txt", BytesIO(b"hello"))
