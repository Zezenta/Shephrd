"""
Utility functions for hashing, deduplication, and markdown chunking.
"""

import hashlib


def norm_hash(text: str) -> str:
    """Computes a normalized SHA-256 hash substring for message deduplication."""
    norm = " ".join((text or "").strip().split())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def append_synced_ids(
    existing_ids: list[str] | None,
    new_ids: list[str | None],
    max_bound: int = 1000,
) -> list[str]:
    """Appends new IDs to existing_ids preserving strict FIFO insertion order, bounding to max_bound."""
    result = list(existing_ids) if existing_ids else []
    seen = set(result)
    for nid in new_ids:
        if nid and nid not in seen:
            seen.add(nid)
            result.append(nid)
    if len(result) > max_bound:
        result = result[-max_bound:]
    return result


def chunk_markdown(text: str, max_chunk: int = 3800) -> list[str]:
    """Splits a long markdown message into clean chunks, preserving code fences and line breaks."""
    if len(text) <= max_chunk:
        return [text]

    chunks = []
    lines = text.splitlines(keepends=True)
    current_chunk = []
    current_len = 0
    in_code_block = False
    code_block_fence = "```"

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            if not in_code_block:
                in_code_block = True
                code_block_fence = stripped
            else:
                in_code_block = False

        if current_len + len(line) > max_chunk and current_chunk:
            chunk_str = "".join(current_chunk)
            if in_code_block:
                chunk_str += "\n```"
            chunks.append(chunk_str.strip())
            current_chunk = []
            current_len = 0
            if in_code_block:
                current_chunk.append(code_block_fence + "\n")
                current_len = len(code_block_fence) + 1

        current_chunk.append(line)
        current_len += len(line)

    if current_chunk:
        chunk_str = "".join(current_chunk).strip()
        if chunk_str:
            chunks.append(chunk_str)

    return chunks if chunks else [text]
