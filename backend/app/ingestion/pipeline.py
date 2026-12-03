from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import BinaryIO, Protocol
from uuid import UUID

MAX_UPLOAD_BYTES = 6_000_000
CHUNKING_VERSION = "words-v1"
CHUNK_WORDS = 250
OVERLAP_WORDS = 40


class OriginalStorage(Protocol):
    def put_original(self, key: str, content: bytes, content_type: str) -> None: ...


@dataclass(frozen=True)
class StoredOriginal:
    workspace_id: str
    filename: str
    storage_key: str
    sha256: str
    size_bytes: int


def store_original(
    storage: OriginalStorage, workspace_id: UUID, filename: str, source: BinaryIO
) -> StoredOriginal:
    extension, content, content_type = _read_original(filename, source)
    digest = sha256(content).hexdigest()
    key = f"workspaces/{workspace_id}/originals/{digest}{extension}"
    storage.put_original(key, content, content_type)
    return StoredOriginal(str(workspace_id), filename, key, digest, len(content))


def _read_original(filename: str, source: BinaryIO) -> tuple[str, bytes, str]:
    extension = Path(filename).suffix.lower()
    if extension not in {".pdf", ".txt"}:
        raise ValueError("Only PDF and UTF-8 plain text files are supported")
    content = source.read(MAX_UPLOAD_BYTES + 1)
    if not content:
        raise ValueError("The document is empty")
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError("The document exceeds the 6 MB upload limit")
    if extension == ".pdf":
        if not content.startswith(b"%PDF-"):
            raise ValueError("The document is missing a PDF header")
        content_type = "application/pdf"
    else:
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("Plain text documents must use UTF-8") from None
        if "\x00" in text:
            raise ValueError("Plain text documents cannot contain NUL bytes")
        content_type = "text/plain"

    return extension, content, content_type


@dataclass(frozen=True)
class DocumentChunk:
    ordinal: int
    page_number: int | None
    text: str


@dataclass(frozen=True)
class PreparedDocument:
    workspace_id: str
    filename: str
    sha256: str
    chunking_version: str
    chunks: tuple[DocumentChunk, ...]


def prepare_document(
    workspace_id: UUID, filename: str, source: BinaryIO
) -> PreparedDocument:
    """Extract and chunk a validated original for later indexing."""
    extension, content, _ = _read_original(filename, source)
    sections = _pdf_pages(content) if extension == ".pdf" else (
        (None, content.decode("utf-8-sig")),
    )
    chunks: list[DocumentChunk] = []
    for page_number, text in sections:
        words = text.split()
        for start in range(0, len(words), CHUNK_WORDS - OVERLAP_WORDS):
            end = start + CHUNK_WORDS
            chunks.append(DocumentChunk(len(chunks), page_number, " ".join(words[start:end])))
            if end >= len(words):
                break
    if not chunks:
        raise ValueError("The document contains no extractable text")
    return PreparedDocument(
        str(workspace_id), filename, sha256(content).hexdigest(), CHUNKING_VERSION, tuple(chunks)
    )


def _pdf_pages(content: bytes) -> Iterator[tuple[int, str]]:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted:
            raise ValueError("Encrypted PDFs are unsupported")
        for page_number, page in enumerate(reader.pages, start=1):
            yield page_number, page.extract_text()
    except PyPdfError:
        raise ValueError("Could not extract text from the PDF") from None
