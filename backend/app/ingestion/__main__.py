import argparse
import json
import os
from dataclasses import asdict
from pathlib import Path
from uuid import UUID

import httpx
from dotenv import load_dotenv

from app.ingestion.pipeline import prepare_document, store_original
from app.providers.supabase_storage import StorageError, SupabaseStorage


def main() -> None:
    parser = argparse.ArgumentParser(description="Upload an original document or preview its chunks")
    parser.add_argument("workspace_id", type=UUID)
    parser.add_argument("file", type=Path)
    parser.add_argument("--preview", action="store_true", help="Print chunks locally without uploading")
    args = parser.parse_args()

    try:
        with args.file.open("rb") as source:
            if args.preview:
                result = prepare_document(args.workspace_id, args.file.name, source)
            else:
                load_dotenv(Path.cwd() / ".env")
                with httpx.Client(timeout=30.0) as client:
                    storage = SupabaseStorage(
                        client,
                        os.environ.get("SUPABASE_URL", ""),
                        os.environ.get("SUPABASE_SECRET_KEY", ""),
                        os.environ.get("SUPABASE_STORAGE_BUCKET", "synapse-documents"),
                    )
                    result = store_original(storage, args.workspace_id, args.file.name, source)
    except (OSError, ValueError, StorageError) as error:
        action = "Preview" if args.preview else "Upload"
        parser.exit(1, f"{action} failed: {error}\n")
    print(json.dumps(asdict(result)))


if __name__ == "__main__":
    main()
