# SynapseAI backend

Run these commands from this directory with Python 3.11 or newer.

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Open http://localhost:8000/docs for the API documentation.
`GET /health/live` returns `{"status":"ok"}` when the API is running.

The [root README](../README.md) describes the architecture and implementation
roadmap.

## Test ingestion in Swagger UI

Open [Swagger UI](http://localhost:8000/docs) and expand **ingestion**.
For either operation, click **Try it out**, enter a workspace UUID such as
`11111111-2222-4333-8444-555555555555`, choose a PDF or UTF-8 text file up to
6 MB in the **file** field, and click **Execute**.

| Operation | Result |
| --- | --- |
| `POST /api/v1/workspaces/{workspace_id}/ingestion/preview` | Returns ordered chunks, page numbers, the SHA-256 hash, and the chunking version. Runs locally without Supabase. |
| `POST /api/v1/workspaces/{workspace_id}/ingestion/originals` | Saves the original to Supabase and returns the storage key, SHA-256 hash, and size. |

For uploads, configure the private Supabase bucket and `.env` as described
below, then restart the server from `backend/` with:

```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --reload --env-file .env
```

Keep the development server bound to localhost. These routes use the supplied
workspace UUID as a namespace and have no workspace authorization.

## Store an original document

1. In your Supabase project's Storage dashboard, create a private bucket named
   `synapse-documents`.
2. Copy `.env.example` to `.env`. Set `SUPABASE_URL` to the project URL and
   `SUPABASE_SECRET_KEY` to a server-side secret key from the project dashboard.
3. Run the command from `backend/` with the intended workspace UUID and a local file.

```powershell
.venv\Scripts\python.exe -m app.ingestion 11111111-2222-4333-8444-555555555555 .\notes.txt
```

The command accepts PDF and UTF-8 text files up to 6 MB and prints a JSON receipt
with the storage key, SHA-256 hash, and byte count. Retrying with the same bytes,
workspace, and file extension uses the same object key. The command is for trusted
operators and uses the supplied UUID as a storage namespace. Workspace membership,
database records, job scheduling, and indexing are future integration steps.

[Supabase private buckets](https://supabase.com/docs/guides/storage/buckets/fundamentals)

## Preview document chunks

Run the ingestion CLI locally after installing the backend dependencies.

```powershell
.venv\Scripts\python.exe -m app.ingestion --preview 11111111-2222-4333-8444-555555555555 .\notes.txt
```

The preview prints JSON with the original's SHA-256, chunking version, and chunks
in document order. It accepts UTF-8 text and PDFs with extractable text. Chunks
use up to 250 words with a 40-word overlap within each page. PDF page numbers
start at 1, and plain text chunks have a null page number. Image-only PDFs
require OCR, and encrypted PDFs are unsupported. Preview runs locally with no
Supabase credentials.
