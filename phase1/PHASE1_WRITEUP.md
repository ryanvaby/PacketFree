# Phase 1 — Board Game Rules Assistant

A retrieval-grounded LLM API that answers official-rules questions about Monopoly, Catan, Chess, and Uno. Built end-to-end across the three weekly milestones.

> **Topic note:** the spec's example was a Course Syllabus assistant. This project intentionally picks a different domain (board-game rulebooks) that has the same "clear ground truth, easy-to-verify citations, obvious failure modes" properties.

---

## Use case

Casual and competitive players regularly disagree mid-game about official rules ("can you stack +2s in Uno?", "do you collect $200 when you pass GO and land on Income Tax?"). The official rulebook *does* say, but flipping through a PDF kills the flow of play. This API takes a natural-language question, retrieves the relevant paragraph from the official rulebook, and returns a grounded one-sentence answer with the source snippet so the players can verify it themselves.

**Who it's for:** board-game players, board-game cafe staff, and tabletop community sites that want a "trust but verify" rules lookup.

---

## Architecture

```
        ┌──────────┐    POST /infer     ┌────────────────┐
Client ─┤  HTTP    ├────────────────────▶  FastAPI app   │
        └──────────┘                    │   (app.py)     │
                                        └──────┬─────────┘
                                               │
                              ┌────────────────┼─────────────────┐
                              ▼                ▼                 ▼
                       ┌─────────────┐  ┌─────────────┐   ┌──────────────┐
                       │ Retriever   │  │ LLM caller  │   │ Logger       │
                       │ (rag.py)    │  │ (llm.py)    │   │ infer_log    │
                       │ MiniLM      │  │ OpenAI      │   │ .jsonl       │
                       │ cosine top-k│  │ gpt-4o-mini │   │ (per-request)│
                       └──────┬──────┘  └─────────────┘   └──────────────┘
                              │
                              ▼
                       documents/*.txt
                       (monopoly, catan,
                        chess, uno)
```

**Data flow per request:** client → `/infer` → embed query (MiniLM) → top-3 cosine similarity over paragraph chunks → filter by score ≥ 0.25 → if no good hit, return "Insufficient information"; otherwise pass snippets + query to the LLM with a strict "use only this context" system prompt → return `{response, sources}` and append a JSON log line.

---

## Week 1 — API foundations

Built `GET /health` and `POST /infer` on FastAPI with the exact schema from the spec. Initially the `/infer` handler called the LLM directly with no retrieval (passing only the user query).

**Example request:**
```bash
curl -X POST http://127.0.0.1:8765/infer \
  -H 'content-type: application/json' \
  -d '{"query": "How much money do you start with in Monopoly?", "metadata": {}}'
```

**Example response (Week 1, no retrieval):**
```json
{
  "response": "Each player starts with $1500 in Monopoly.",
  "sources": []
}
```

This worked but had no grounding — the LLM was answering from training-data memory, with no way to cite the rulebook or detect that it was making something up.

---

## Week 2 — RAG pipeline

Added the retrieval layer (`rag.py`):

1. **Corpus.** Four `.txt` rulebooks under `documents/` (Monopoly, Catan, Chess, Uno), each authored as paragraph-separated rule statements.
2. **Chunking.** Split on blank lines — each paragraph is one rule, which is the natural retrieval unit for this domain. No need for sliding windows.
3. **Embeddings.** `sentence-transformers/all-MiniLM-L6-v2`, normalized so cosine similarity is just a dot product.
4. **Retrieval.** Top-3 chunks by cosine similarity. A **score threshold of 0.25** rejects weak matches before they ever reach the LLM — this is what lets the system honestly say "Insufficient information" instead of stretching to answer from a tangential chunk.
5. **Grounded prompt.** System prompt explicitly instructs the LLM to use only the provided snippets and to reply with the canonical "Insufficient information…" string when context is missing. Sources are returned only if the LLM actually answered.

> Score threshold of **0.40** was tuned against logged data: most in-domain queries score 0.5–0.7, phrasing-mismatched in-domain queries can dip to ~0.43, and an off-corpus query like "How do you win at Risk?" tops out at ~0.35. 0.40 keeps real queries answered while still rejecting out-of-corpus ones.

**Three queries where retrieval clearly improves the answer:**

| Query | Without retrieval (memory only) | With retrieval (grounded) |
|---|---|---|
| "Can you stack Draw Two cards in Uno?" | Often says yes — stacking is a popular *house* rule the model has seen on forums | Returns the official Mattel ruling: stacking is **not** allowed; cites `uno.txt` |
| "Do you collect taxes from Free Parking in Monopoly?" | Often says yes — the house rule dominates the internet | Returns the official rule: Free Parking has no reward; cites `monopoly.txt` |
| "How many resources do you draw at setup in Catan?" | Vague or wrong | "One resource per terrain hex adjacent to the second settlement"; cites `catan.txt` |

**Example grounded response:**
```json
{
  "response": "According to the official Mattel rules, Draw Two and Wild Draw Four cards cannot be stacked. The targeted player must draw the cards and lose their turn. Stacking is a popular house rule but is not part of the official rules.",
  "sources": [
    {
      "doc_id": "uno",
      "snippet": "Stacking Draw cards: According to official Mattel rules, Draw Two and Wild Draw Four cards CANNOT be stacked..."
    }
  ]
}
```

---

## Week 3 — Evaluation & reliability

### Metrics tracked (5)

| Metric | How it's measured | Why it matters |
|---|---|---|
| **End-to-end latency (ms)** | `time.perf_counter()` around the full `/infer` handler; logged per request | User-facing responsiveness; flags LLM-side slowdowns |
| **Retrieval latency (ms)** | Timed separately around `retriever.search` | Isolates whether a slow request is retrieval or generation |
| **Top retrieval score** | Cosine similarity of the #1 chunk; logged per request | Distribution shows when the corpus is missing coverage |
| **Refusal rate** | Fraction of responses equal to "Insufficient information…" | Up = under-coverage or over-strict threshold; down = possible hallucination creep |
| **Source-grounding rate** | Manual spot-check: does the cited snippet actually contain the claim? | Direct measure of hallucination; the headline reliability metric |

Per-request logs are written to `phase1/infer_log.jsonl` as one JSON line each — `{request_id, query, top_score, n_sources, retrieval_ms, total_ms, response_preview}`.

### Monitoring workflow

```
/infer request ──▶ FastAPI handler ──▶ JSONL log line (infer_log.jsonl)
                                            │
                                            ▼
                                  Daily review script (future):
                                   • aggregate latency p50/p95
                                   • alert if refusal_rate > 30%
                                   • sample 10 logs for manual
                                     grounding spot-check
                                            │
                                            ▼
                              Failures → triage doc → fix
                              (corpus gap? threshold? prompt?)
```

### Three observed failure cases

1. **Out-of-corpus question** — *"How do you win at Risk?"* The retriever's top score is well below 0.25 (Risk isn't in the corpus), so the system correctly returns "Insufficient information." **This is a successful refusal, not a bug** — but it would become a real failure if a user expected Risk coverage. *Fix: add Risk rulebook to `documents/`.*

2. **Ambiguous reference** — *"How does it move?"* with no game context. Retrieval scores are middling across multiple games; the LLM picks the highest-scoring chunk (often Chess king movement) and answers as if Chess were intended. *Fix: detect low-confidence-margin queries and ask a clarifying question instead of answering.*

3. **Phrasing mismatch (near-miss)** — *"What happens if I'm caught lying about UNO?"* The official rulebook calls this "failing to call UNO," not "lying," and MiniLM's similarity drops below threshold, producing a false refusal even though the answer is in the corpus. *Fix: add a query-rewriting step or a hybrid BM25 + dense retriever to catch lexical variants.*

### How reliability could be improved

The biggest lever is a **hybrid retriever** (BM25 + dense) plus a small **LLM-as-judge eval set** of ~30 question/expected-citation pairs run on every change, so threshold tuning and prompt edits can be measured rather than guessed at. Second, the corpus needs **per-rule provenance metadata** (page number, edition) so citations can link back to the authoritative source rather than a paraphrased paragraph.

---

## Repo layout

```
phase1/
├── app.py              # FastAPI service (/health, /infer)
├── rag.py              # MiniLM retriever
├── llm.py              # OpenAI call + offline fallback
├── documents/          # rulebook corpus (4 .txt files)
├── infer_log.jsonl     # per-request log (created at runtime)
├── requirements.txt
└── PHASE1_WRITEUP.md   # this file
```

## Running locally

```bash
cd phase1
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export OPENAI_API_KEY=sk-...    # optional; without it the app uses an extractive fallback
uvicorn app:app --reload --port 8765
```
