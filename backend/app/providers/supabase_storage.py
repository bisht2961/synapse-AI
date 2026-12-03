import re
from urllib.parse import quote

import httpx


class StorageError(RuntimeError):
    """An upload could not be confirmed by object storage."""


class SupabaseStorage:
    def __init__(
        self, client: httpx.Client, project_url: str, secret_key: str, bucket: str
    ) -> None:
        url = httpx.URL(project_url)
        if url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment or url.path != "/":
            raise ValueError("SUPABASE_URL must be an HTTPS project URL")
        if not secret_key.startswith("sb_secret_") or not secret_key.isascii() or any(
            character.isspace() for character in secret_key
        ):
            raise ValueError("SUPABASE_SECRET_KEY must be a Supabase server secret key")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", bucket):
            raise ValueError("SUPABASE_STORAGE_BUCKET must contain only letters, digits, underscores, or hyphens")
        self._client = client
        self._endpoint = f"{project_url.rstrip('/')}/storage/v1/object/{bucket}"
        self._secret_key = secret_key

    def put_original(self, key: str, content: bytes, content_type: str) -> None:
        try:
            response = self._client.post(
                f"{self._endpoint}/{quote(key, safe='/')}",
                content=content,
                headers={
                    "apikey": self._secret_key,
                    "content-type": content_type,
                    "x-upsert": "true",
                },
                follow_redirects=False,
            )
        except httpx.RequestError:
            raise StorageError("Could not reach Supabase Storage") from None
        if not response.is_success:
            raise StorageError(f"Supabase Storage rejected the upload (HTTP {response.status_code})")
