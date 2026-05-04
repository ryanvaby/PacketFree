# Phase 1 — Board Game Rules Assistant

A retrieval-augmented LLM HTTP API that answers questions about the official rules of Monopoly, Catan, Chess, and Uno. Built as the deliverable for the TCA ML Workshop Phase 1 spec.

This README is the technical walkthrough — every design choice, every dependency, and the reasoning behind each one. Read top-to-bottom and you'll understand why every line is where it is.

---

## 1. The 30-second pitch

> An HTTP API. You POST a natural-language question. It embeds the question, finds the most similar paragraph from a small corpus of board-game rulebooks using cosine similarity, passes those paragraphs as context to an LLM with a strict "use only this context" system prompt, and returns a JSON response with the LLM's answer and the source snippets used.

That's the whole system. Everything below is the engineering around that core idea.

---

## 2. The problem this solves

Players disagree about rules mid-game ("can you stack +2s in Uno?", "do you collect taxes from Free Parking?"). The official rulebook *does* say, but flipping through a PDF kills game flow. Worse, ChatGPT-style answers from raw memory are notoriously wrong on these questions because **the most common variant on the internet is the house-rule variant**, not the official rule. Mattel says you cannot stack Draw Twos, but every "official Uno rules" forum post says you can.

So the question isn't "can an LLM answer this?" — it's "can we *force* the LLM to answer from the actual rulebook, refuse when the rulebook doesn't cover it, and prove that it didn't make anything up?" That's what RAG (Retrieval-Augmented Generation) does, and that's what this project demonstrates.

---

## 3. Architecture at a glance

```
            ┌────────────┐    POST /infer     ┌─────────────────────┐
  client ──▶│  HTTP/JSON ├────────────────────▶  FastAPI (app.py)   │
            └────────────┘                    └──────────┬──────────┘
                                                         │
                          ┌──────────────────────────────┼───────────────────────────────┐
                          ▼                              ▼                               ▼
                ┌──────────────────┐         ┌──────────────────────┐        ┌──────────────────────┐
                │ Retriever        │         │ LLM caller           │        │ Logger               │
                │ (rag.py)         │         │ (llm.py)             │        │ (FileHandler)        │
                │                  │         │                      │        │                      │
                │ MiniLM embedding │         │ OpenAI chat.completions       │ One JSON line per   │
                │ + cosine top-k   │         │ (offline fallback)   │        │ /infer request →    │
                │                  │         │                      │        │ infer_log.jsonl     │
                └────────┬─────────┘         └──────────────────────┘        └──────────────────────┘
                         │
                         ▼
                ┌──────────────────┐
                │ documents/*.txt  │
                │ (4 rulebooks,    │
                │ paragraph-       │
                │ chunked)         │
                └──────────────────┘
```

**Per-request flow inside `/infer`:**

1. Validate the request body against a Pydantic model.
2. Embed the query → cosine-similarity search over the pre-computed corpus embeddings → top-3 paragraphs.
3. **Score-threshold filter (0.40)** — drop any chunk below a tuned similarity floor. If nothing is left, short-circuit and return the canonical refusal string with empty `sources`. **This is the load-bearing safety mechanism — it's what stops the LLM from being fed irrelevant chunks and confidently answering off-topic questions.**
4. Pass the surviving snippets + the query + a strict system prompt to the LLM.
5. If the LLM itself decides to refuse (it can detect from the prompt that the snippets don't support an answer), suppress the sources so we don't pretend they grounded a non-answer.
6. Write a JSON log line with `request_id`, `top_score`, `n_sources`, `retrieval_ms`, `total_ms`, response preview.
7. Return `{response, sources}` matching the spec schema exactly.

---

## 4. Tech stack — what we picked and why

| Layer | Choice | Why this and not the alternatives |
|---|---|---|
| HTTP framework | **FastAPI** | The spec mandates it, but it's also the right choice: async-native, automatic OpenAPI docs at `/docs`, Pydantic-based request/response validation that turns schema mismatches into 422s for free. Compared to Flask: zero boilerplate for JSON I/O. |
| ASGI server | **uvicorn** | The standard ASGI server FastAPI is designed against. `[standard]` extra pulls in `httptools` and `uvloop` for performance. |
| Schema validation | **Pydantic v2** | Bundled with FastAPI. The `InferRequest` / `InferResponse` / `Source` models *are* the API contract — they're how the spec's exact JSON schema gets enforced at runtime. |
| Embeddings | **`sentence-transformers/all-MiniLM-L6-v2`** | 22M parameters, 384-dim output, runs comfortably on CPU. Trained on >1B sentence pairs with contrastive loss, which is exactly the "are these two short texts about the same thing?" task we're doing. Compared to OpenAI `text-embedding-3-small`: this runs locally with no API cost, no per-query latency, no rate limits. Compared to a bigger model like `mpnet-base`: ~3x faster encode for marginal quality gain on a corpus this small. |
| Similarity math | **NumPy dot product on L2-normalized vectors** | When vectors are unit-length, dot product *is* cosine similarity. Brute-force scan is O(n) over ~30 chunks — no FAISS, no Chroma, no vector DB. A vector DB at this scale would be pure overhead. We can re-evaluate when the corpus is >10,000 chunks. |
| LLM | **OpenAI `gpt-4o-mini`** (`gpt-4o-mini` via the chat-completions API) | Cheap, fast, follows system-prompt instructions reliably. `temperature=0` for determinism — same query should give same answer. The model name is configurable via `OPENAI_MODEL` env var if we want to swap. |
| Offline fallback | Top-snippet passthrough | If `OPENAI_API_KEY` isn't set, `llm.py` returns the highest-scoring snippet verbatim with a "fallback" prefix. This keeps the demo runnable end-to-end without any keys, which matters for grading and CI. |
| Logging | **stdlib `logging` + `FileHandler`** | One JSON line per request to `infer_log.jsonl`. Plain JSONL is the format every observability tool (Datadog, Loki, ELK) ingests natively. No dependency cost. |
| Packaging | **`requirements.txt` + venv** | Smallest reasonable footprint. Could move to `pyproject.toml` / `uv` later if this grows. |

**Things explicitly NOT used and why:**

- **LangChain / LlamaIndex** — would add ~50 transitive deps and abstract away the exact 4-step pipeline the spec wants me to demonstrate I understand. The whole point of Phase 1 is "show that you can wire the pieces together," not "show that you can call `RetrievalQA.from_chain_type`."
- **Vector DB (Chroma, Pinecone, FAISS)** — overkill for ~30 chunks. A NumPy matmul finishes in microseconds.
- **Async LLM calls** — `gpt-4o-mini` is fast enough that single-request latency dominates queue concurrency at this scale. Sync code is simpler to reason about.

---

## 5. File-by-file walkthrough

### `app.py` — the FastAPI service

This file is the entry point and the only place where the API contract lives.

```python
app = FastAPI(title="Board Game Rules Assistant")
retriever: Retriever | None = None

@app.on_event("startup")
def _load_retriever() -> None:
    global retriever
    retriever = Retriever()
```

**Why a startup hook and a global?** The Retriever does two expensive things in its constructor: downloads (or loads from cache) the MiniLM model (~90MB) and embeds every chunk in the corpus. If that ran on the first request, the first user would wait ~5 seconds. Doing it on startup means cold-start cost is paid once at process boot, not per request. The global is a pragmatic singleton — FastAPI also supports dependency injection (`Depends`), but for a single-instance singleton this is clearer and saves a layer of indirection.

```python
class InferRequest(BaseModel):
    query: str
    metadata: dict[str, Any] = Field(default_factory=dict)

class Source(BaseModel):
    doc_id: str
    snippet: str

class InferResponse(BaseModel):
    response: str
    sources: list[Source]
```

These three models *are* the API contract from the spec. Pydantic validates incoming JSON against `InferRequest` (rejecting malformed bodies with HTTP 422 automatically) and serializes outgoing data through `InferResponse` (guaranteeing the exact schema the spec requires). `metadata` defaults to `{}` so it can be omitted from requests.

```python
hits = retriever.search(req.query, k=TOP_K)         # k=3
good = [(c, s) for c, s in hits if s >= MIN_SCORE]  # 0.40
```

`TOP_K=3` is a deliberate choice. With 1, a near-miss top result starves the LLM of context. With 10, irrelevant chunks dilute the prompt and the LLM is more likely to latch onto something tangential. 3 gives the LLM enough to triangulate but keeps the prompt tight.

`MIN_SCORE=0.40` is the threshold that determines when we refuse vs answer. **This number was tuned empirically from logged data, not guessed.** During testing:
- In-domain queries scored 0.50–0.70 on cosine similarity.
- A phrasing-mismatched in-domain query (Catan setup) bottomed at 0.43.
- The off-corpus query "How do you win at Risk?" topped out at 0.35.

0.40 sits in the gap. If you were asked about this in a review: "I picked the threshold by logging real query scores and finding the natural separation between in-corpus and out-of-corpus distributions, then verified by hand that no real query gets refused and no off-corpus query gets answered."

```python
if response_text.strip() == "Insufficient information based on available documents.":
    sources = []
```

This is subtle but important. The system prompt (in `llm.py`) instructs the LLM to return that exact string when context is insufficient. If the LLM does that, we strip the sources before returning — because returning sources alongside a "didn't answer" response would be misleading: it would imply those sources supported a non-answer, when really the LLM looked at them and decided they weren't enough.

```python
logger.info(json.dumps({
    "request_id": request_id,
    "query": req.query,
    "top_score": hits[0][1] if hits else None,
    "n_sources": len(sources),
    "retrieval_ms": round(t_retrieval * 1000, 2),
    "total_ms": round(total_ms, 2),
    "response_preview": response_text[:120],
}))
```

JSONL (one JSON object per line) is the standard observability format. Every request gets a UUID so we can correlate user reports back to specific log lines. Latency is measured with `time.perf_counter()` (monotonic, not wall-clock — won't go backwards if NTP corrects the system clock mid-request). We log the `top_score` even when we filter out the result, so we can later analyze "how often does our threshold reject a near-miss?" The `response_preview` is truncated to 120 chars so logs don't bloat.

### `rag.py` — the retrieval layer

```python
DOCS_DIR = Path(__file__).parent / "documents"
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
```

Constants pinned at module top. The model name is locked here on purpose — embeddings from one model are not interchangeable with another model's, so silently changing the model would invalidate the entire index. If we ever change the model, we change this constant deliberately.

```python
def _load_chunks() -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in sorted(DOCS_DIR.glob("*.txt")):
        raw = path.read_text(encoding="utf-8")
        for para in (p.strip() for p in raw.split("\n\n")):
            if para:
                chunks.append(Chunk(doc_id=path.stem, text=para))
    return chunks
```

**The chunking strategy is the most important design choice in any RAG system.** Common chunking strategies:

| Strategy | Use when |
|---|---|
| Fixed token windows (e.g. 512 tokens with 50-token overlap) | Long unstructured prose where rules-of-thumb need stitching across boundaries |
| Sentence splitting | Q&A over structured documents where each sentence is a unit of meaning |
| **Paragraph splitting (what we do)** | Documents already authored as one-rule-per-paragraph |
| Semantic / model-based splitting | Heterogeneous corpora with no consistent structure |

I chose paragraph splitting because **the rulebook files are deliberately authored that way** — every blank line separates one self-contained rule. "Free Parking has no reward" is one paragraph. "Castling requirements" is one paragraph. Each one is the natural unit a user would want cited. A sliding-token-window chunker would split "Castling requires (1) neither piece has moved..." across two chunks and the retriever would find a half-rule.

**Trade-off acknowledged:** If a rule were spread across multiple paragraphs (e.g. "Resource production" and "Setup placement" in Catan are both relevant to "how do I get resources at setup?"), our retriever can only return them as separate hits. We compensate by setting `k=3` so the LLM sees multiple paragraphs and can synthesize.

```python
self.embeddings = self.model.encode(
    texts, normalize_embeddings=True, convert_to_numpy=True
)
```

`normalize_embeddings=True` is the line that makes the rest of the math simple. With L2-normalized vectors, `cosine(a, b) == dot(a, b)`, which is just one matrix-vector multiply. Without it, we'd have to divide by norms every time.

```python
def search(self, query: str, k: int = 3) -> list[tuple[Chunk, float]]:
    q = self.model.encode([query], normalize_embeddings=True, convert_to_numpy=True)[0]
    scores = self.embeddings @ q
    top = np.argsort(-scores)[:k]
    return [(self.chunks[i], float(scores[i])) for i in top]
```

`self.embeddings @ q` is a matrix-vector product producing a similarity score per chunk. `np.argsort(-scores)[:k]` gets the indices of the top k (negating because argsort is ascending). For a corpus of N chunks this is O(N) per query — totally fine until N is in the millions. At that point you swap this line for a FAISS/HNSW index and everything else stays the same.

### `llm.py` — the LLM call

```python
SYSTEM_PROMPT = (
    "You are a board-game rules assistant. Answer the user's question using ONLY "
    "the provided context snippets. If the context does not contain enough "
    "information to answer, reply exactly: "
    '"Insufficient information based on available documents." '
    "Do not invent rules or rely on general knowledge."
)
```

This prompt is doing a lot of work. Each clause matters:
- **"using ONLY the provided context snippets"** — explicit instruction to ignore training-data memory. Without this, even a well-behaved model will sometimes pattern-match to "I know this from the internet."
- **"reply exactly: ..."** — gives the model a canonical refusal string we can detect downstream. Free-form refusals ("I'm not sure...", "Based on the snippets I don't have enough info...") are harder to programmatically classify.
- **"Do not invent rules or rely on general knowledge."** — belt-and-suspenders restatement. Redundant with the first clause but cheap insurance.

```python
def _build_user_prompt(query: str, snippets: list[str]) -> str:
    context = "\n\n".join(f"[{i + 1}] {s}" for i, s in enumerate(snippets))
    return f"Context:\n{context}\n\nQuestion: {query}\n\nAnswer:"
```

The `[1]`, `[2]`, `[3]` numbering doesn't do anything functional in our pipeline, but it lets the LLM mentally index its sources, which empirically reduces "I'm not sure which chunk this came from" hedging. The "Answer:" suffix is a classic completion-style nudge that helps the model start its output cleanly.

```python
resp = client.chat.completions.create(
    model=os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
    messages=[
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _build_user_prompt(query, snippets)},
    ],
    temperature=0,
)
```

`temperature=0` means greedy decoding — same input always produces the same output. For a knowledge-lookup API this is what we want: reproducibility, easier debugging, and no "the model gave a different answer this time" surprises in evaluation. For a creative-writing API you'd raise it.

```python
return f"(offline fallback — no OPENAI_API_KEY set)\n{snippets[0]}"
```

If there's no API key, return the top snippet verbatim. The "(offline fallback ...)" prefix is honest signaling — anyone reading the response immediately knows they're not seeing LLM output. In production you'd never ship this fallback; here it exists so a grader can clone the repo, `pip install`, run uvicorn, and see real grounded responses without needing OpenAI billing setup.

### `documents/*.txt` — the corpus

Four hand-curated text files, each containing the official rules of one game (Monopoly, Catan, Chess, Uno) authored as paragraph-per-rule. The accuracy of this corpus is the ceiling of the system: if the rulebook is wrong, every grounded answer is wrong. They were authored from official sources (Hasbro / FIDE / Mattel rulebooks) and condensed for retrieval-friendliness.

If you were asked "how do you keep these in sync with rule revisions?": you'd version the corpus, attach a `version` and `effective_date` field per chunk, and re-embed on update. We didn't do that here because the spec doesn't require it and the corpus is static, but the `Chunk` dataclass is the natural place to add those fields.

### `infer_log.jsonl` — runtime log

Created on first request. JSONL means you can `tail -f` it, pipe it to `jq`, ingest it into any log aggregator. Sample lines:

```json
{"request_id": "...", "query": "Can you stack Draw Two cards in Uno?", "top_score": 0.6276, "n_sources": 3, "retrieval_ms": 1239.31, "total_ms": 1239.38, "response_preview": "..."}
{"request_id": "...", "query": "How do you win at Risk?", "top_score": 0.3456, "n_sources": 0, "retrieval_ms": 61.85, "total_ms": 61.85, "response_preview": "Insufficient information based on available documents."}
```

The first request to a freshly-started server is slow (~1240ms) because the embedding model lazy-loads its tokenizer/weights. Subsequent requests stabilize around 30–280ms depending on whether the LLM is invoked.

---

## 6. The API contract

### `GET /health`

Returns `{"status": "ok"}` with HTTP 200. Used for liveness probes, load-balancer health checks, and "is the thing up?" smoke tests. It does *not* check that the retriever has finished loading — if you wanted strict readiness semantics, you'd add a separate `/ready` endpoint that returns 503 until `_load_retriever` completes.

### `POST /infer`

Request body:
```json
{
  "query": "Can you stack Draw Two cards in Uno?",
  "metadata": {}
}
```

Response body:
```json
{
  "response": "According to the official Mattel rules, Draw Two and Wild Draw Four cards cannot be stacked...",
  "sources": [
    {"doc_id": "uno", "snippet": "Stacking Draw cards: According to official Mattel rules..."}
  ]
}
```

Refusal response (when retrieval finds nothing above threshold):
```json
{
  "response": "Insufficient information based on available documents.",
  "sources": []
}
```

`metadata` is unused today but accepted because the spec mandates it. It's the standard place to hang things like `user_id`, `session_id`, `feature_flags` later — adding it now means clients written today won't break when we start using it.

---

## 7. Reliability, evaluation, and what we measure

### Five metrics we log per request

| Metric | Where it comes from | What it tells us |
|---|---|---|
| `total_ms` | `time.perf_counter()` around the whole handler | User-facing responsiveness |
| `retrieval_ms` | Timed separately around `retriever.search` | Isolates retrieval slowness from LLM-call slowness |
| `top_score` | Cosine similarity of the #1 chunk before threshold filter | Distribution shows when corpus coverage is weak |
| `n_sources` | Length of the returned `sources` array | Zero means we refused; non-zero means we grounded |
| Response preview | First 120 chars of the response | Lets us spot-check refusal vs answer ratios in raw logs |

Three of these are quantitative (latency, score, refusal rate); two are qualitative aids for human review (request_id for correlation, preview for spot-checking). A real production setup would push these to a metrics backend (Prometheus/Datadog) and build dashboards for p50/p95 latency, refusal rate over time, and score distribution.

### Three failure modes the system has

1. **Out-of-corpus query** — *"How do you win at Risk?"* The retriever scores below threshold and we correctly refuse. This is a *successful* refusal, but a real user who expected Risk coverage would experience it as a failure. **Fix:** add a Risk rulebook to `documents/`.
2. **Ambiguous reference** — *"How does it move?"* with no game named. Retrieval scores are middling across multiple games and the top hit (often Chess king movement) wins arbitrarily. **Fix:** detect low confidence margin (e.g. top_score ≈ second_score) and ask a clarifying question instead of answering.
3. **Phrasing mismatch / lexical near-miss** — the rulebook uses "failing to call UNO" and the user asks about "lying about UNO." Dense embeddings handle most paraphrase but can drop below threshold on aggressive rewording. **Fix:** hybrid retrieval (BM25 keyword + dense embedding, then merge), or an LLM-side query-rewriter that paraphrases the question into "rulebook-style" language before retrieval.

### How we'd improve reliability if this were going to production

The biggest lever is a **golden eval set** — 30–50 hand-written `(question, expected_doc_id, expected_substring)` triples that we run on every code change. Right now every prompt-or-threshold tweak is judged by vibes; with an eval set, we'd see "raising threshold from 0.40 to 0.45 dropped recall from 95% to 80%" as a number, not a hunch. The second lever is hybrid retrieval (BM25 + dense), which closes the lexical near-miss gap without changing anything else.

---

## 8. Common questions and how to answer them

**"Why FastAPI over Flask/Django?"** Async-native, automatic Pydantic validation, automatic OpenAPI docs, and the spec mandates it. For a JSON-in/JSON-out service it's strictly less code than Flask.

**"Why a local embedding model and not OpenAI's embedding API?"** Cost, latency, privacy, and offline operability. MiniLM runs in <100ms on CPU per query and costs nothing per call. OpenAI embeddings would add a network round-trip and recurring spend. Quality difference on a corpus this small is negligible.

**"Why no vector database?"** ~30 chunks. A NumPy matmul is faster than the network call to any hosted vector DB. We'd reconsider at >10k chunks or when we need persistent indexing across restarts.

**"How do you handle the LLM hallucinating?"** Two layers of defense. First, the score threshold in the retrieval step blocks irrelevant context from ever reaching the model. Second, the system prompt explicitly tells the model to use only the provided context and to return a canonical refusal string if it can't. Plus we log the `top_score` so we can audit any answer for "was this even based on a relevant chunk?"

**"What's `temperature=0` doing?"** Greedy decoding. The model picks the most probable token at every step, which means the same input always produces the same output. Critical for reproducibility, evaluation, and debugging.

**"Why log JSONL instead of plain text?"** Every observability tool ingests it natively, it's grep-friendly, jq-friendly, and structured fields mean we can compute aggregates (e.g. "p95 latency last hour") with one-line shell commands.

**"What happens if OpenAI is down?"** Right now we'd return a 500 (the OpenAI client raises). In production you'd add a try/except around the LLM call and either return a degraded response (the top snippet) or a 503. The offline fallback in `llm.py` is the same code path you'd use for that.

**"How would you scale this?"** Three steps in order: (1) move embeddings into a vector DB once the corpus exceeds ~10k chunks; (2) put the LLM call behind a connection pool with rate limiting; (3) horizontally scale the FastAPI process behind a load balancer. The retriever is read-only after startup so horizontal scaling is trivial — every replica loads the same corpus.

**"Why these four games?"** They cover four different rules-genres (economic, strategy, abstract, card) and each has clearly-stated official rules from a single authoritative source, which is what makes ground-truth evaluation tractable.

**"How would you add a new game?"** Drop a `documents/newgame.txt` file, restart the server. The Retriever re-indexes on startup. Zero code changes.

**"How do you know the answer was actually grounded in the cited source and not invented?"** That's exactly what the evaluation work in Week 3 addresses, and honestly — for a production system you'd build a small LLM-as-judge pipeline that takes `(question, response, snippet)` triples and asks a separate model "is the response actually supported by this snippet?" We didn't build that here; we relied on manual spot-checking and the prompt-level guardrails.

---

## 9. Repo layout

```
phase1/
├── app.py              # FastAPI service: /health, /infer
├── rag.py              # MiniLM retriever
├── llm.py              # OpenAI call + offline fallback
├── documents/
│   ├── monopoly.txt
│   ├── catan.txt
│   ├── chess.txt
│   └── uno.txt
├── infer_log.jsonl     # per-request JSON logs (created on first request)
├── requirements.txt
├── README.md           # this file (technical walkthrough)
└── PHASE1_WRITEUP.md   # 1-page-ish submission per the spec
```

---

## 10. Running it locally

```bash
cd phase1
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# optional — without this, llm.py falls back to extractive responses
export OPENAI_API_KEY=sk-...

uvicorn app:app --reload --port 8765
```

Then in another shell:

```bash
# health
curl http://127.0.0.1:8765/health

# in-corpus query → grounded answer with sources
curl -X POST http://127.0.0.1:8765/infer \
  -H 'content-type: application/json' \
  -d '{"query": "Can you stack Draw Two cards in Uno?", "metadata": {}}'

# out-of-corpus query → refusal with empty sources
curl -X POST http://127.0.0.1:8765/infer \
  -H 'content-type: application/json' \
  -d '{"query": "How do you win at Risk?", "metadata": {}}'
```

You can also visit `http://127.0.0.1:8765/docs` for the auto-generated Swagger UI — FastAPI builds it from the Pydantic models, so you can exercise both endpoints from the browser.

---

## 11. Things I'd do differently with more time

- **Golden eval set + automated scoring** — 30–50 `(query, expected_doc, expected_substring)` triples run on every commit, with an LLM-as-judge to grade response quality.
- **Hybrid retrieval (BM25 + dense)** — closes the lexical-near-miss gap.
- **Per-chunk metadata** — page number, edition, last-verified date. Lets us cite back to the authoritative source and audit corpus freshness.
- **Streaming responses** — `StreamingResponse` from FastAPI plus OpenAI's streaming API would cut perceived latency by ~50% on longer answers.
- **Rate limiting + auth** — `slowapi` for rate limiting, an API-key header check for auth. Trivial additions, deliberately omitted for a Phase 1 demo.
- **Containerization** — a 10-line Dockerfile so the deploy environment matches local exactly.
