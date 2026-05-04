"""FastAPI service for the Board Game Rules Assistant.

Endpoints:
    GET  /health  -> {"status": "ok"}
    POST /infer   -> {"response": str, "sources": [{"doc_id", "snippet"}]}

Run locally:
    uvicorn phase1.app:app --reload
or, from inside phase1/:
    uvicorn app:app --reload
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel, Field

from llm import generate
from rag import Retriever

# --- Logging setup (Week 3): one JSON line per /infer request --------------
LOG_PATH = Path(__file__).parent / "infer_log.jsonl"
logger = logging.getLogger("infer")
logger.setLevel(logging.INFO)
_handler = logging.FileHandler(LOG_PATH)
_handler.setFormatter(logging.Formatter("%(message)s"))
logger.addHandler(_handler)

# Threshold below which we treat retrieval as "no relevant evidence".
# Tuned empirically on logged queries: most in-domain hits score 0.5–0.7,
# phrasing-mismatched in-domain queries can dip to ~0.43, and out-of-corpus
# queries (e.g. "How do you win at Risk?") top out around 0.35.
MIN_SCORE = 0.40
TOP_K = 3

app = FastAPI(title="Board Game Rules Assistant")
retriever: Retriever | None = None


class Source(BaseModel):
    doc_id: str
    snippet: str


class InferRequest(BaseModel):
    query: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class InferResponse(BaseModel):
    response: str
    sources: list[Source]


@app.on_event("startup")
def _load_retriever() -> None:
    global retriever
    retriever = Retriever()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/infer", response_model=InferResponse)
def infer(req: InferRequest) -> InferResponse:
    assert retriever is not None, "Retriever not initialized"
    request_id = str(uuid.uuid4())
    t0 = time.perf_counter()

    hits = retriever.search(req.query, k=TOP_K)
    t_retrieval = time.perf_counter() - t0

    # Filter weak matches before passing to the LLM — prevents grounding the
    # response in an unrelated chunk just because it was the top of a bad list.
    good = [(c, s) for c, s in hits if s >= MIN_SCORE]

    if not good:
        response_text = "Insufficient information based on available documents."
        sources: list[Source] = []
    else:
        snippets = [c.text for c, _ in good]
        t1 = time.perf_counter()
        response_text = generate(req.query, snippets)
        t_llm = time.perf_counter() - t1

        if response_text.strip() == "Insufficient information based on available documents.":
            # LLM declined to answer — don't pretend the chunks supported it.
            sources = []
        else:
            sources = [Source(doc_id=c.doc_id, snippet=c.text) for c, _ in good]

    total_ms = (time.perf_counter() - t0) * 1000
    logger.info(json.dumps({
        "request_id": request_id,
        "query": req.query,
        "top_score": hits[0][1] if hits else None,
        "n_sources": len(sources),
        "retrieval_ms": round(t_retrieval * 1000, 2),
        "total_ms": round(total_ms, 2),
        "response_preview": response_text[:120],
    }))

    return InferResponse(response=response_text, sources=sources)
