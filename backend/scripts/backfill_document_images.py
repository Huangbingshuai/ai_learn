"""Dry-run by default; queue a bounded image-aware rebuild with --enqueue."""

import argparse

from app.config import Settings
from app.db import make_session_factory
from app.services.document_image_backfill import count_ready_documents, queue_ready_documents


def main() -> None:
    parser = argparse.ArgumentParser(description="Requeue existing READY PDF/DOCX indexes")
    parser.add_argument("--limit", type=int, default=10, help="maximum documents in this batch")
    parser.add_argument(
        "--enqueue",
        action="store_true",
        help="queue this batch; without this flag the command only reports counts",
    )
    args = parser.parse_args()
    if args.limit < 1 or args.limit > 500:
        parser.error("--limit must be between 1 and 500")

    settings = Settings()
    sessions = make_session_factory(settings.database_url)
    with sessions() as session:
        available = count_ready_documents(session)
    queued = 0
    if args.enqueue:
        with sessions.begin() as session:
            queued = queue_ready_documents(session, limit=args.limit)
    print(f"ready_pdf_docx={available} batch_limit={args.limit} queued={queued}")
    if not args.enqueue:
        print("Dry run only. Add --enqueue to queue the next bounded batch.")


if __name__ == "__main__":
    main()
