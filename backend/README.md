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

Open [Swagger UI](http://localhost:8000/docs). Under **workspaces**, expand
`GET /api/v1/workspaces/demo`, click **Try it out**, then **Execute**. Copy
the `workspace_id` from the response. This endpoint returns a fixed demo UUID
for local testing.

Choose a PDF or UTF-8 text file up to 6 MB and enter the workspace UUID.
For the authenticated document operations, use **Authorize** in Swagger UI
and supply a Supabase user access token. Uploads require a workspace owner,
admin, or editor membership.

| Operation | Result |
| --- | --- |
| POST /api/v1/workspaces/{workspace_id}/ingestion/preview | Returns chunks and page numbers locally. |
| POST /api/v1/workspaces/{workspace_id}/ingestion/originals | Stores the original in the private bucket and returns a storage receipt. |
| POST /api/v1/workspaces/{workspace_id}/documents | Stores the original and returns HTTP 202 with document, version, and job IDs after committing the ingestion records. |
| GET /api/v1/workspaces/{workspace_id}/documents/{document_id}/chunks | Returns the version state, total chunk count, and a page of chunk text and page numbers. Workspace members can read this endpoint. |

### Use a dummy token locally

Set `SYNAPSE_LOCAL_UPLOAD_USER_ID` in `backend/.env` to the UUID of a user
with upload permission in the workspace. Use the same UUID as `workspace_members.user_id`
in the setup below. Only set this variable for local testing.

Start the API from `backend/` with `python -m uvicorn app.main:app --env-file .env`.
In Swagger **Authorize**, paste `local-test-token` and retry the upload.
Storage and database configuration are still required.

## Run background ingestion

1. Create the private bucket and configure the Supabase settings below.
2. Apply the schema to PostgreSQL with pgvector installed.

   ~~~powershell
   psql $env:DATABASE_URL -v ON_ERROR_STOP=1 -f app/db/ingestion.sql
   ~~~

3. Provision a workspace and upload membership. The demo endpoint supplies the
   example UUID. Replace the user UUID with the user's Supabase Auth ID.

   ~~~sql
   INSERT INTO workspaces (id) VALUES ('11111111-2222-4333-8444-555555555555');
   INSERT INTO workspace_members (workspace_id, user_id, role)
   VALUES ('11111111-2222-4333-8444-555555555555', '<supabase-user-uuid>', 'owner');
   ~~~

4. Set `DATABASE_URL` and `OPENROUTER_API_KEY` in `.env` for Supabase
   PostgreSQL and OpenRouter. The API and indexing worker call
   `https://openrouter.ai/api/v1/embeddings` with `openai/text-embedding-3-small`
   and 1536 dimensions by default. Set `EMBEDDING_MODEL` to an OpenRouter model
   slug and `EMBEDDING_DIMENSION` to its supported output size to override them.
   The default model keeps its existing database identifier for compatibility
   with indexed documents. Changing the model or dimensions requires reindexing.
   Use SUPABASE_PUBLISHABLE_KEY if you want a separate key for Auth verification.
5. Start the API from backend/.

   ~~~sh
   python -m uvicorn app.main:app --env-file .env
   ~~~

### How an upload becomes an index

1. **Upload the file.** Send the PDF or UTF-8 text file as the multipart field
   `file` to `POST /api/v1/workspaces/{workspace_id}/documents` with a Supabase
   bearer token. The API checks the caller's upload permission and stores the
   original in the private Supabase Storage bucket.
2. **Save the IDs from the response.** After committing the document version
   and its indexing job in PostgreSQL, the API returns HTTP 202 with
   `document_id`, `version_id`, `job_id`, and `state: PENDING`. In Swagger UI,
   look under **Response body**. Uploading the same filename to the same
   workspace keeps the `document_id` and creates a new version and job.
3. **Let indexing run in the background.** The API process downloads the
   original, extracts text, and splits it into chunks while the version is
   `PROCESSING`. During `INDEXING`, it generates embeddings in batches and
   saves them with the chunk text and page numbers in PostgreSQL. The version
   becomes `READY` when indexing finishes or `FAILED` if processing fails.
4. **Check status and read chunks.** Send an authenticated request to
   `GET /api/v1/workspaces/{workspace_id}/documents/{document_id}/chunks?version_id={version_id}`.
   The response includes the version's `state` and `chunk_count`. Chunks appear
   when the state is `READY`. Omit `version_id` to check the latest upload,
   or use `limit` and `offset` to page through chunks in document order.

If the API process exits mid-ingestion, upload the file again through
`POST /documents` to start a new version. The `/ingestion/originals` endpoint
and the default CLI command return storage receipts. The preview endpoint
and CLI preview mode return chunks for inspection. Use `POST /documents`
to get a document ID and start indexing.

## Store an original document

1. In your Supabase project's Storage dashboard, create a private bucket named
   `synapse-documents`.
2. Create `.env`. Set `SUPABASE_URL` to the project URL and
   `SUPABASE_SECRET_KEY` to a server-side secret key from the project dashboard.
3. Run the command from `backend/` with the intended workspace UUID and a local file.

```powershell
.venv\Scripts\python.exe -m app.ingestion 11111111-2222-4333-8444-555555555555 .\notes.txt
```

The command accepts PDF and UTF-8 text files up to 6 MB and prints a JSON receipt
with the storage key, SHA-256 hash, and byte count. Retrying with the same bytes,
workspace, and file extension uses the same object key. The command is for trusted
operators and uses the supplied UUID as a storage namespace. Use the authenticated
HTTP document endpoint to queue ingestion.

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

## Query indexed documents

In Swagger, authorize with a workspace member's Supabase token and send
`POST /api/v1/workspaces/{workspace_id}/queries` with a body such as
`{"question":"How do I restart the service?","limit":3}`.

Simple catalog requests such as "give me the list of the titles." or "List documents"
return uploaded filenames once per document across all ingestion states. These requests
skip embedding and generation, ignore the excerpt limit and return no excerpt citations.
To ask about titles inside a file, specify the file in the question.

When a question matches one document by filename stem, retrieval is scoped to that
document. Spaces and hyphens are interchangeable and numeric download suffixes like
(1) are ignored. If no version is ready, the answer reports the ingestion state.
A summary uses the retrieved excerpts and may omit parts of a long document.

For other questions the endpoint uses the ingestion embedding settings to rank chunks by cosine
similarity. It searches active, ready versions with the matching embedding
model and dimension. It sends the question, filenames and retrieved excerpt text to
OpenRouter using OPENROUTER_API_KEY. Set LLM_MODEL to override the default
openai/gpt-4o-mini. Numbers like [1] in the answer refer to IDs in the full
list of retrieved excerpts. Each citation includes the filename, document and version IDs,
chunk ordinal, page number, excerpt text, and cosine similarity score.
Empty retrieval or a model response of ABSTAIN returns `abstained: true`.
Provider failures and missing or unknown citation IDs return HTTP 502.
The backend checks citation IDs but does not verify factual support.

### Streaming answers

POST the same authenticated JSON request to
`/api/v1/workspaces/{workspace_id}/queries/stream`. Use a streaming HTTP client
such as fetch or curl -N. Each server-sent event has a JSON data field.

- `citations` supplies the retrieved excerpts in `citations` before generation.
- `delta` supplies provisional `text` to append to the draft.
- `done` contains the complete regular query response. Replace the draft with
  this result. Catalog and retrieval-only responses emit just this event.
- `error` supplies a safe `detail` message if generation or citation validation
  fails. Discard the draft on error or disconnect without done.

Authentication, embedding and search failures retain their HTTP status codes.
Once streaming starts, errors arrive inside the HTTP 200 stream.

## Advanced context construction

Both regular and streaming queries use the same [context builder](app/retrieval/context.py)
before generation. Each endpoint retrieves up to 20 authorized chunks by cosine
similarity. FastEmbed reranks them locally with `Xenova/ms-marco-MiniLM-L-6-v2`.

### Selection and citation order

1. Walk the ranked candidates until `limit` chunks fit (default 3, range 1-10)
   or the candidates run out. Skip empty chunks and exact duplicates after
   normalizing whitespace. Matching is case-sensitive across all sources.
2. For each candidate, merge consecutive ordinals from the same document,
   version and page in source order. Keep the longest exact sequence of words
   shared by the end of one chunk and the start of the next only once.
3. Count the resulting prompt after merging. If it exceeds the budget, skip
   the whole candidate and try the next one. If nothing fits, the endpoint
   abstains without calling the generation model.
4. Order merged excerpts by their highest-ranked chunk and number citations
   from 1 in prompt order. Each citation reports the inclusive range
   `ordinal` through `end_ordinal` and the original cosine `score` of its
   highest-ranked chunk.

For example, if chunks 5, 12 and 4 from one page rank in that order and all
fit, `limit: 3` produces two citations. Citation 1 contains chunks 4 and 5 in
reading order and uses chunk 5's score. Citation 2 contains chunk 12.

### Token budget

`INPUT_TOKEN_BUDGET` defaults to 4,096 tokens for the system prompt and
serialized user message, including the question, filenames, citation IDs and
excerpt text. Allow separately for chat framing and up to 800 output tokens.

The backend uses `tiktoken` with GPT-4o mini's `o200k_base` encoding. Counts
are estimates for models with other tokenizers. The vocabulary downloads on
first use. If loading fails, the process counts UTF-8 bytes conservatively
until restart.

### Reranker setup and fallback

Run `uv sync --extra dev` to install dependencies. The first query with multiple
candidates downloads the model from Hugging Face unless already cached.
Set `FASTEMBED_CACHE_PATH` to use a persistent cache. Each process reuses its
loaded model. If scoring fails, the service logs a warning and uses dense order.

## Retry failed indexing

Send an authenticated POST to
`/api/v1/workspaces/{workspace_id}/documents/{document_id}/retry` with no body.
Upload permission is required. Only the latest version in FAILED state is eligible.
The API returns 409 for other states and 404 for a missing document or version.
A 202 response contains the same document_id and version_id, a new job_id and
state PENDING. The retry replaces the failed job (including its error history),
clears partial chunks and reprocesses the stored original in the background.
Use the chunks endpoint to check progress.
