"""
Incoming WhatsApp images: reading bridge events and grouping them into one prompt.
"""

import asyncio
import os
import re
from dataclasses import dataclass, field

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}

# Agents replace a pasted image with this marker inside the prompt text
_IMAGE_MARKER = re.compile(r"\[Image #\d+\]\s*")
_DOWNLOAD_FAILURE_NOTE = re.compile(r"\n?\[[a-z_]+ could not be downloaded\]")


def strip_image_markers(text: str) -> str:
    return _IMAGE_MARKER.sub("", text or "").strip()


def is_image_message(data: dict) -> bool:
    """True for photos, and for image files sent as a document (uncompressed)."""
    media_type = data.get("mediaType")
    return media_type == "image" or (
        media_type == "document" and str(data.get("mime") or "").startswith("image/")
    )


def image_path(data: dict) -> str | None:
    """Local path of the downloaded image, or None when it cannot be pasted into an agent."""
    path = next(iter(data.get("mediaUrls") or []), None)
    if not isinstance(path, str) or not path.isprintable() or not os.path.isabs(path):
        return None
    if os.path.splitext(path)[1].lower() not in IMAGE_EXTENSIONS or not os.path.isfile(path):
        return None
    return path


def image_caption(data: dict) -> str:
    """Caption typed by the user, without the placeholders the bridge adds."""
    body = _DOWNLOAD_FAILURE_NOTE.sub("", data.get("body") or "").strip()
    return "" if body == f"[{data.get('mediaType')} received]" else body


@dataclass
class ImageBatch:
    """Images and texts of one chat waiting to be sent together."""

    deadline: float = 0.0  # event loop time
    images: list[str] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    holds: int = 0  # voice notes still being transcribed
    flush_now: bool = False
    task: asyncio.Task | None = None  # waits for the batch and sends it
    wake: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def text(self) -> str:
        return "\n".join(t for t in self.texts if t)

    def flush(self):
        self.flush_now = True
        self.wake.set()

    async def wait_until_ready(self):
        """Returns once the quiet interval has passed (or flush() was called) and nothing holds the batch."""
        loop = asyncio.get_running_loop()
        while True:
            remaining = 0.0 if self.flush_now else self.deadline - loop.time()
            if remaining <= 0 and not self.holds:
                return
            self.wake.clear()
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=remaining if remaining > 0 else None)
            except asyncio.TimeoutError:
                pass
