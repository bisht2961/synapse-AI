import re
from urllib.parse import quote

import httpx


class StorageError(RuntimeError):
    """An object storage operation failed."""

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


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
        self._download_endpoint = f"{project_url.rstrip('/')}/storage/v1/object/authenticated/{bucket}"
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


    def delete_originals(self, keys: list[str]) -> None:
        for start in range(0, len(keys), 1000):
            try:
                response = self._client.request(
                    "DELETE", self._endpoint, json={"prefixes": keys[start:start + 1000]},
                    headers={"apikey": self._secret_key}, follow_redirects=False,
                )
            except httpx.RequestError:
                raise StorageError("Could not reach Supabase Storage") from None
            if not response.is_success:
                raise StorageError(f"Storage deletion failed (HTTP {response.status_code})")

    def get_original(self, key: str) -> bytes:
        from app.ingestion.pipeline import MAX_UPLOAD_BYTES

        try:
            with self._client.stream(
                "GET", f"{self._download_endpoint}/{quote(key, safe='/')}",
                headers={"apikey": self._secret_key}, follow_redirects=False,
            ) as response:
                if not response.is_success:
                    raise StorageError(
                        f"Supabase Storage rejected the download (HTTP {response.status_code})",
                        permanent=response.status_code < 500 and response.status_code not in {408, 429},
                    )
                content = bytearray()
                for block in response.iter_bytes(chunk_size=65536):
                    content.extend(block)
                    if len(content) > MAX_UPLOAD_BYTES:
                        raise StorageError("Stored original exceeds the upload limit", permanent=True)
                return bytes(content)
        except httpx.RequestError:
            raise StorageError("Could not reach Supabase Storage") from None
