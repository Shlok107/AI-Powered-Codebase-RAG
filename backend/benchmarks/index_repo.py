"""Index a repository ZIP through the real upload + indexing pipeline and time it.

Usage (from backend/, with DATABASE_URL and EMBEDDING_PROVIDER set):
    python -m benchmarks.index_repo path/to/repo.zip [--name NAME]

Prints one JSON object: repository id, files, chunks and seconds per phase.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

from sqlalchemy import func, select

from app.core.config import get_settings
from app.db.models import (
    BackgroundJob, CodeChunk, JobStatus, JobType, Repository, RepositorySourceType, RepositoryStatus,
)
from app.db.session import session_context
from app.services.embeddings import create_embedding_provider
from app.services.repository_ingestion import ingest_repository
from app.services.safe_archive import SafeArchiveExtractor
from app.workers.indexing_worker import run_indexing_job


async def main(zip_path: Path, name: str) -> dict:
    settings = get_settings()
    content = zip_path.read_bytes()
    # Load the model before timing so the numbers measure indexing, not the model download.
    provider = create_embedding_provider()
    await provider.embed_text("warm up")

    t0 = time.perf_counter()
    async with session_context() as session:
        repository = Repository(display_name=name, source_type=RepositorySourceType.ZIP_UPLOAD,
                                source_metadata={"original_filename": zip_path.name, "size_bytes": len(content)},
                                status=RepositoryStatus.PROCESSING)
        session.add(repository)
        await session.flush()
        extract_result = await SafeArchiveExtractor(settings).extract(content, str(repository.id))
        await ingest_repository(session, repository.id, extract_result)
        repository.file_count = extract_result.file_count
        repository.detected_languages = extract_result.languages
        repository.status = RepositoryStatus.PENDING
        job = BackgroundJob(repository_id=repository.id, job_type=JobType.INDEXING, status=JobStatus.QUEUED)
        session.add(job)
        await session.commit()
        repo_id, job_id = repository.id, job.id
    t1 = time.perf_counter()
    await run_indexing_job(str(repo_id), str(job_id))
    t2 = time.perf_counter()

    async with session_context() as session:
        chunks = await session.scalar(select(func.count()).select_from(CodeChunk).where(CodeChunk.repository_id == repo_id))
        repository = await session.get(Repository, repo_id)
        status = repository.status.value if hasattr(repository.status, "value") else str(repository.status)
    return {"repository_id": str(repo_id), "name": name, "status": status, "files": extract_result.file_count,
            "chunks": chunks, "ingest_seconds": round(t1 - t0, 2), "index_seconds": round(t2 - t1, 2),
            "chunks_per_second": round(chunks / (t2 - t1), 1) if t2 > t1 else None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path)
    parser.add_argument("--name")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(main(args.zip, args.name or args.zip.stem))))
