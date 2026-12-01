"""
Local Whisper transcription, run as a separate process by shepherd.transcription.

Usage: python -m shepherd.transcribe_worker <audio> <model> <language or ''> <prompt or ''>
Prints {"text": ...} as JSON. A separate process keeps the model's memory out of the
daemon and lets a stuck transcription be killed. Only models already on disk are used.
"""

import json
import os
import sys


def main() -> int:
    audio, model_name, language, prompt = sys.argv[1:5]
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.nice(5)  # yield to interactive work

    from faster_whisper import WhisperModel

    model = WhisperModel(model_name, device="cpu", compute_type="int8", local_files_only=True)
    segments, _ = model.transcribe(
        audio, language=language or None, initial_prompt=prompt or None, vad_filter=True
    )
    text = " ".join(s.text.strip() for s in segments)
    print(json.dumps({"text": text}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
