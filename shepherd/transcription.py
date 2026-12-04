"""
Voice note transcription: the configured providers in order (OpenAI, Groq, Mistral, Deepgram,
ElevenLabs, AssemblyAI, Gemini), and the local faster-whisper models when none works.
"""

import asyncio
import base64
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
    STT_PROMPT,
    STT_PROVIDER_ORDER,
    STT_PROVIDERS,
    STT_TIMEOUT_SECONDS,
    stt_key,
    stt_model,
)

logger = logging.getLogger("shepherd.transcription")

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # OpenAI's and Groq's limit; the smallest of the providers
OPENAI_EXTENSIONS = {".flac", ".mp3", ".mp4", ".mpeg", ".mpga", ".m4a", ".ogg", ".wav", ".webm"}
MIME_TYPES = {
    ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".mp3": "audio/mpeg", ".mpeg": "audio/mpeg",
    ".mpga": "audio/mpeg", ".m4a": "audio/mp4", ".mp4": "audio/mp4", ".wav": "audio/wav", ".webm": "audio/webm",
    ".flac": "audio/flac", ".aac": "audio/aac",
}

# Providers speaking OpenAI's /audio/transcriptions
OPENAI_COMPATIBLE = {
    "openai": OPENAI_BASE_URL,
    "groq": "https://api.groq.com/openai/v1",
    "mistral": "https://api.mistral.ai/v1",
}
URLS = {
    "deepgram": "https://api.deepgram.com/v1/listen",
    "elevenlabs": "https://api.elevenlabs.io/v1/speech-to-text",
    "assemblyai": "https://api.assemblyai.com/v2",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
}
NAMES = {
    "openai": "OpenAI", "groq": "Groq", "mistral": "Mistral", "deepgram": "Deepgram",
    "elevenlabs": "ElevenLabs", "assemblyai": "AssemblyAI", "gemini": "Gemini",
}


class TranscriptionError(Exception):
    """No engine could transcribe the audio."""


@dataclass
class Transcript:
    text: str    # empty when no speech was detected
    engine: str  # the provider ("openai", "groq"...) or "local:<model>"


def _vocabulary() -> list[str]:
    return [w.strip() for w in STT_PROMPT.split(",") if w.strip()]


class Transcriber:
    def __init__(
        self,
        api_key: str = OPENAI_API_KEY,
        base_url: str = OPENAI_BASE_URL,
        local_models: list[str] | None = None,
        keys: dict[str, str] | None = None,
        providers: list[str] | None = None,
        urls: dict[str, str] | None = None,
    ):
        """`keys` holds the other providers' keys (read from the environment by default),
        `providers` the order to try them in, with "local" for the downloaded models."""
        if keys is None:
            keys = {p: stt_key(p) for p in STT_PROVIDER_ORDER if p != "openai"}
        self.keys = {**keys, "openai": api_key}
        self.urls = {**URLS, **OPENAI_COMPATIBLE, "openai": base_url, **(urls or {})}
        self.urls = {k: v.rstrip("/") for k, v in self.urls.items()}
        self.providers = providers if providers is not None else STT_PROVIDERS
        unknown = [p for p in self.providers if p != "local" and p not in NAMES]
        if unknown:
            logger.warning(f"Unknown voice providers ignored: {', '.join(unknown)}")
        self.local_models = STT_LOCAL_MODELS if local_models is None else local_models
        # The local model uses up to ~2 GB of RAM and most of the CPU: one at a time
        self._local_lock = asyncio.Lock()

    @property
    def api_key(self) -> str:
        return self.keys.get("openai", "")

    def active_providers(self) -> list[str]:
        """The providers that will be tried, in order."""
        return [p for p in self.providers if p == "local" or (p in NAMES and self.keys.get(p))]

    async def transcribe(self, path: str) -> Transcript:
        if not os.path.isfile(path):
            raise TranscriptionError("audio file not found")

        for provider in self.active_providers():
            if provider == "local":
                async with self._local_lock:
                    for model in self.local_models:
                        try:
                            return Transcript(await self._local(path, model), f"local:{model}")
                        except Exception as e:
                            logger.warning(f"Local transcription with '{model}' failed: {e!r}")
                continue
            try:
                return Transcript(await self._remote(provider, path), provider)
            except Exception as e:
                logger.warning(f"{NAMES[provider]} transcription unavailable, trying the next engine: {e!r}")
        raise TranscriptionError("no voice provider or local model could transcribe the audio")

    async def _remote(self, provider: str, path: str) -> str:
        if os.path.getsize(path) > MAX_UPLOAD_BYTES:
            raise TranscriptionError("file exceeds the 25 MB upload limit")
        with open(path, "rb") as f:
            audio = f.read()
        ext = os.path.splitext(path)[1].lower()
        timeout = aiohttp.ClientTimeout(total=STT_TIMEOUT_SECONDS, connect=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            if provider in OPENAI_COMPATIBLE:
                return await self._openai_like(session, provider, audio, ext)
            return await getattr(self, f"_{provider}")(session, audio, ext)

    async def _json(self, resp: aiohttp.ClientResponse) -> dict:
        if resp.status not in (200, 201):
            # The body is not logged: auth errors quote part of the key
            raise TranscriptionError(f"HTTP {resp.status}")
        return await resp.json(content_type=None)

    async def _openai_like(self, session: aiohttp.ClientSession, provider: str, audio: bytes, ext: str) -> str:
        model = stt_model(provider)
        # verbose_json carries per-segment confidence, but only whisper models support it
        verbose = "whisper" in model
        form = aiohttp.FormData()
        # A neutral file name: only the extension matters
        form.add_field("file", audio, filename=f"audio{ext if ext in OPENAI_EXTENSIONS else '.ogg'}")
        form.add_field("model", model)
        form.add_field("response_format", "verbose_json" if verbose else "json")
        if STT_LANGUAGE:
            form.add_field("language", STT_LANGUAGE)
        if STT_PROMPT and provider != "mistral":
            form.add_field("prompt", STT_PROMPT)
        async with session.post(
            f"{self.urls[provider]}/audio/transcriptions",
            data=form,
            headers={"Authorization": f"Bearer {self.keys[provider]}"},
        ) as resp:
            data = await self._json(resp)

        segments = data.get("segments")
        if segments:
            # Whisper invents text over silence; these are its own thresholds for discarding it
            return " ".join(
                s["text"].strip() for s in segments
                if not (s.get("no_speech_prob", 0) > 0.6 and s.get("avg_logprob", 0) < -1.0)
            ).strip()
        return data["text"].strip()

    async def _deepgram(self, session: aiohttp.ClientSession, audio: bytes, ext: str) -> str:
        model = stt_model("deepgram")
        params = [("model", model), ("smart_format", "true"), ("punctuate", "true")]
        if STT_LANGUAGE:
            params.append(("language", STT_LANGUAGE))
        elif model.startswith("nova-3"):
            params.append(("language", "multi"))
        else:
            params.append(("detect_language", "true"))
        if model.startswith("nova-3"):
            params += [("keyterm", w) for w in _vocabulary()]
        async with session.post(
            self.urls["deepgram"],
            params=params,
            data=audio,
            headers={
                "Authorization": f"Token {self.keys['deepgram']}",
                "Content-Type": MIME_TYPES.get(ext, "audio/ogg"),
            },
        ) as resp:
            data = await self._json(resp)
        return data["results"]["channels"][0]["alternatives"][0]["transcript"].strip()

    async def _elevenlabs(self, session: aiohttp.ClientSession, audio: bytes, ext: str) -> str:
        form = aiohttp.FormData()
        form.add_field("file", audio, filename=f"audio{ext or '.ogg'}", content_type=MIME_TYPES.get(ext, "audio/ogg"))
        form.add_field("model_id", stt_model("elevenlabs"))
        form.add_field("tag_audio_events", "false")
        if STT_LANGUAGE:
            form.add_field("language_code", STT_LANGUAGE)
        async with session.post(
            self.urls["elevenlabs"], data=form, headers={"xi-api-key": self.keys["elevenlabs"]}
        ) as resp:
            data = await self._json(resp)
        return data["text"].strip()

    async def _assemblyai(self, session: aiohttp.ClientSession, audio: bytes, ext: str) -> str:
        base, headers = self.urls["assemblyai"], {"authorization": self.keys["assemblyai"]}
        async with session.post(f"{base}/upload", data=audio, headers=headers) as resp:
            upload_url = (await self._json(resp))["upload_url"]
        job: dict = {"audio_url": upload_url}
        if STT_LANGUAGE:
            job["language_code"] = STT_LANGUAGE
        else:
            job["language_detection"] = True
        if stt_model("assemblyai"):
            job["speech_models"] = [m.strip() for m in stt_model("assemblyai").split(",") if m.strip()]
        if _vocabulary():
            job["keyterms_prompt"] = _vocabulary()
        async with session.post(f"{base}/transcript", json=job, headers=headers) as resp:
            transcript_id = (await self._json(resp))["id"]
        # Transcribed in the background: asked again until done (the session's timeout bounds it)
        while True:
            async with session.get(f"{base}/transcript/{transcript_id}", headers=headers) as resp:
                data = await self._json(resp)
            if data.get("status") == "completed":
                return (data.get("text") or "").strip()
            if data.get("status") == "error":
                # Its message may describe the audio, never the key
                raise TranscriptionError(f"AssemblyAI: {str(data.get('error'))[:120]}")
            await asyncio.sleep(1)

    async def _gemini(self, session: aiohttp.ClientSession, audio: bytes, ext: str) -> str:
        instruction = (
            "Transcribe this voice note word for word, in the language spoken. Reply with the transcription "
            "only, no comments. If nobody speaks, reply with nothing."
        )
        if STT_LANGUAGE:
            instruction += f" The language is {STT_LANGUAGE}."
        if STT_PROMPT:
            instruction += f" Words it may contain: {STT_PROMPT}."
        body = {
            "contents": [{"parts": [
                {"text": instruction},
                {"inline_data": {"mime_type": MIME_TYPES.get(ext, "audio/ogg"),
                                 "data": base64.b64encode(audio).decode()}},
            ]}],
            "generationConfig": {"temperature": 0},
        }
        async with session.post(
            f"{self.urls['gemini']}/models/{stt_model('gemini')}:generateContent",
            json=body,
            headers={"x-goog-api-key": self.keys["gemini"]},
        ) as resp:
            data = await self._json(resp)
        candidates = data.get("candidates") or []
        if not candidates:
            raise TranscriptionError("Gemini returned no answer")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        return "".join(p.get("text", "") for p in parts).strip()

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
