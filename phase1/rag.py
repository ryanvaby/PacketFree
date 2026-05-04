"""Retrieval over the board-game rulebook corpus.

Builds a sentence-transformer embedding index over paragraph-sized chunks
at startup, then exposes search() for top-k cosine similarity retrieval.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from sentence_transformers import SentenceTransformer

DOCS_DIR = Path(__file__).parent / "documents"
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"


@dataclass
class Chunk:
    doc_id: str
    text: str


def _load_chunks() -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in sorted(DOCS_DIR.glob("*.txt")):
        raw = path.read_text(encoding="utf-8")
        # Split on blank lines — each rulebook is already paragraph-structured.
        for para in (p.strip() for p in raw.split("\n\n")):
            if para:
                chunks.append(Chunk(doc_id=path.stem, text=para))
    return chunks


class Retriever:
    def __init__(self) -> None:
        self.model = SentenceTransformer(MODEL_NAME)
        self.chunks = _load_chunks()
        texts = [c.text for c in self.chunks]
        self.embeddings = self.model.encode(
            texts, normalize_embeddings=True, convert_to_numpy=True
        )

    def search(self, query: str, k: int = 3) -> list[tuple[Chunk, float]]:
        q = self.model.encode([query], normalize_embeddings=True, convert_to_numpy=True)[0]
        scores = self.embeddings @ q  # cosine sim since both are L2-normalized
        top = np.argsort(-scores)[:k]
        return [(self.chunks[i], float(scores[i])) for i in top]
