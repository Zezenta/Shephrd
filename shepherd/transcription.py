"""
Voice note transcription: OpenAI Whisper first, local faster-whisper when it is unavailable.
"""

import asyncio
import json
import logging
import os
import signal
import sys
from dataclasses import dataclass

import aiohttp

from shepherd.config import (
    OPENAI_API_KEY,
    OPENAI_BASE_URL,
    PROJECT_ROOT,
    STT_LANGUAGE,
    STT_LOCAL_MODELS,
    STT_LOCAL_TIMEOUT_SECONDS,
    STT_OPENAI_MODEL,
    STT_OPENAI_TIMEOUT_SECONDS,
    STT_PROMPT,
)

logger = logging.getLogger("shepherd.transcription")

OPENAI_MAX_BYTES = 25 * 1024 * 1024
OPENAI_EXTENSIONS = {".flac", ".mp3", ".mp4", ".mpeg", ".mpga", ".m4a", ".ogg", ".wav", ".webm"}


class TranscriptionError(Exception):
    """No engine could transcribe the audio."""


@dataclass
class Transcript:
    text: str    # empty when no speech was detected
    engine: str  # "openai" or "local:<model>"


class Transcriber:
    def __init__(
        self,
        api_key: str = OPENAI_API_KEY,
        base_url: str = OPENAI_BASE_URL,
        local_models: list[str] | None = None,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.local_models = STT_LOCAL_MODELS if local_models is None else local_models
        # The local model uses up to ~2 GB of RAM and most of the CPU: one at a time
        self._local_lock = asyncio.Lock()

    async def transcribe(self, path: str) -> Transcript:
        if not os.path.isfile(path):
            raise TranscriptionError("audio file not found")

        if self.api_key:
            try:
                return Transcript(await self._openai(path), "openai")
            except Exception as e:
                logger.warning(f"OpenAI transcription unavailable, using the local model: {e!r}")

        async with self._local_lock:
            for model in self.local_models:
                try:
                    return Transcript(await self._local(path, model), f"local:{model}")
                except Exception as e:
                    logger.warning(f"Local transcription with '{model}' failed: {e!r}")
        raise TranscriptionError("neither OpenAI nor the local model could transcribe the audio")

    async def _openai(self, path: str) -> str:
        if os.path.getsize(path) > OPENAI_MAX_BYTES:
            raise TranscriptionError("file exceeds OpenAI's 25 MB limit")
        ext = os.path.splitext(path)[1].lower()
        with open(path, "rb") as f:
            audio = f.read()

        # verbose_json carries per-segment confidence, but only whisper models support it
        verbose = STT_OPENAI_MODEL.startswith("whisper")
        form = aiohttp.FormData()
        # A neutral file name: OpenAI only needs the extension
        form.add_field("file", audio, filename=f"audio{ext if ext in OPENAI_EXTENSIONS else '.ogg'}")
        form.add_field("model", STT_OPENAI_MODEL)
        form.add_field("response_format", "verbose_json" if verbose else "json")
        if STT_LANGUAGE:
            form.add_field("language", STT_LANGUAGE)
        if STT_PROMPT:
            form.add_field("prompt", STT_PROMPT)

        timeout = aiohttp.ClientTimeout(total=STT_OPENAI_TIMEOUT_SECONDS, connect=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                f"{self.base_url}/audio/transcriptions",
                data=form,
                headers={"Authorization": f"Bearer {self.api_key}"},
            ) as resp:
                if resp.status != 200:
                    # The body is not logged: auth errors quote part of the key
                    raise TranscriptionError(f"HTTP {resp.status}")
                data = await resp.json()

        segments = data.get("segments")
        if segments:
            # Whisper invents text over silence; these are its own thresholds for discarding it
            return " ".join(
                s["text"].strip() for s in segments
                if not (s.get("no_speech_prob", 0) > 0.6 and s.get("avg_logprob", 0) < -1.0)
            ).strip()
        return data["text"].strip()

    async def _local(self, path: str, model: str) -> str:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "shepherd.transcribe_worker", path, model, STT_LANGUAGE, STT_PROMPT,
            cwd=PROJECT_ROOT,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=STT_LOCAL_TIMEOUT_SECONDS)
        finally:
            # Timeout or shutdown: do not leave the model running
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()
        if proc.returncode != 0:
            lines = stderr.decode("utf-8", errors="replace").strip().splitlines()
            raise TranscriptionError(lines[-1][:200] if lines else f"exit code {proc.returncode}")
        return json.loads(stdout.decode("utf-8").strip().splitlines()[-1])["text"].strip()
