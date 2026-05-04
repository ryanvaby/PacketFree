"""LLM call wrapper.

Uses OpenAI when OPENAI_API_KEY is set; otherwise falls back to a deterministic
extractive answer built from the retrieved snippets so the system is runnable
end-to-end without an API key.
"""
from __future__ import annotations

import os

SYSTEM_PROMPT = (
    "You are a board-game rules assistant. Answer the user's question using ONLY "
    "the provided context snippets. If the context does not contain enough "
    "information to answer, reply exactly: "
    '"Insufficient information based on available documents." '
    "Do not invent rules or rely on general knowledge."
)


def _build_user_prompt(query: str, snippets: list[str]) -> str:
    context = "\n\n".join(f"[{i + 1}] {s}" for i, s in enumerate(snippets))
    return f"Context:\n{context}\n\nQuestion: {query}\n\nAnswer:"


def generate(query: str, snippets: list[str]) -> str:
    if not snippets:
        return "Insufficient information based on available documents."

    api_key = os.environ.get("OPENAI_API_KEY")
    if api_key:
        from openai import OpenAI

        client = OpenAI(api_key=api_key)
        resp = client.chat.completions.create(
            model=os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": _build_user_prompt(query, snippets)},
            ],
            temperature=0,
        )
        return resp.choices[0].message.content.strip()

    # Offline fallback: return the top snippet verbatim, prefixed for clarity.
    return f"(offline fallback — no OPENAI_API_KEY set)\n{snippets[0]}"
