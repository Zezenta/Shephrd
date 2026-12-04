"""
Utility functions for hashing, deduplication, and markdown chunking.
"""

import os
import stat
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
    """Splits a long markdown message into chunks of at most max_chunk characters.

    Code fences cut by a split are closed at the end of one chunk and reopened
    at the start of the next. Lines longer than the budget are hard-split.
    """
    if len(text) <= max_chunk:
        return [text]

    fence_close = "\n```"
    # Room left for a reopened fence line and the closing fence
    reserve = min(40, max_chunk // 3)
    budget = max(1, max_chunk - reserve)

    lines: list[str] = []
    for line in text.splitlines(keepends=True):
        while len(line) > budget:
            lines.append(line[:budget])
            line = line[budget:]
        if line:
            lines.append(line)

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    in_code_block = False
    fence = "```"

    def flush():
        body = "".join(current).strip("\n")
        if in_code_block:
            body += fence_close
        if body.strip():
            chunks.append(body)

    for line in lines:
        # Always leave room for a closing fence: this line may open a block
        if current and current_len + len(line) > max_chunk - len(fence_close):
            flush()
            current = []
            current_len = 0
            if in_code_block:
                current.append(fence + "\n")
                current_len = len(fence) + 1

        current.append(line)
        current_len += len(line)

        stripped = line.strip()
        if stripped.startswith("```"):
            if in_code_block:
                in_code_block = False
            else:
                in_code_block = True
                fence = stripped[:reserve - 2] if len(stripped) > reserve - 2 else stripped

    if current:
        in_code_block_at_end = in_code_block
        in_code_block = False  # an unclosed fence in the source stays unclosed
        flush()
        in_code_block = in_code_block_at_end

    return chunks if chunks else [text]


def check_private_folder(path: str) -> None:
    """Raises unless only this user can use (or replace) the sockets in the folder."""
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise RuntimeError(f"{path} must be a directory owned by this user with mode 0700")


def prune_old_files(folders: list[str], max_age_seconds: float, now: float | None = None) -> int:
    """Deletes regular files older than max_age_seconds directly inside the folders. Returns how many."""
    import time

    now = time.time() if now is None else now
    removed = 0
    for folder in folders:
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for item in entries:
            try:
                if item.is_file(follow_symlinks=False) and now - item.stat(follow_symlinks=False).st_mtime > max_age_seconds:
                    os.unlink(item.path)
                    removed += 1
            except OSError:
                pass
    return removed
