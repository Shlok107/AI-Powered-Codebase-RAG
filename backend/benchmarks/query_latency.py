"""Time the retrieval queries against an indexed repository.

Usage (from backend/): python -m benchmarks.query_latency REPOSITORY_ID [--runs 5]

Questions come from the evaluation dataset. Query embeddings are computed once up front,
so vector and keyword timings measure only the database query; "retrieve" is the full
hybrid path the chat API uses, including embedding the question.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
import uuid

from app.db.session import async_session_maker
from app.evaluation.dataset import load_dataset
from app.services.embeddings import create_embedding_provider
from app.services.retrieval import RetrievalService


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(p / 100 * (len(ordered) - 1)))]


async def main(repository_id: uuid.UUID, dataset: str, runs: int) -> dict:
    questions = [q["question"] for q in load_dataset(dataset)["questions"]]
    provider = create_embedding_provider()
    service = RetrievalService(provider)
    embeddings = [await provider.embed_text(q) for q in questions]
    timings: dict[str, list[float]] = {"vector": [], "keyword": [], "retrieve": []}
    async with async_session_maker() as session:
        # One untimed pass warms the database caches.
        for question, embedding in zip(questions, embeddings):
            await service._vector_search(session, repository_id, embedding, 12)
            await service._keyword_search(session, repository_id, question, 12)
        for _ in range(runs):
            for question, embedding in zip(questions, embeddings):
                for name, call in (
                    ("vector", lambda: service._vector_search(session, repository_id, embedding, 12)),
                    ("keyword", lambda: service._keyword_search(session, repository_id, question, 12)),
                    ("retrieve", lambda: service.retrieve(session, repository_id, question, 6)),
                ):
                    start = time.perf_counter()
                    await call()
                    timings[name].append((time.perf_counter() - start) * 1000)
    return {name: {"p50_ms": round(statistics.median(v), 2), "p95_ms": round(percentile(v, 95), 2),
                   "queries": len(v)} for name, v in timings.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository_id", type=uuid.UUID)
    parser.add_argument("--dataset", default="evaluation/datasets/codebase-rag-v2.json")
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    print(json.dumps(asyncio.run(main(args.repository_id, args.dataset, args.runs))))
