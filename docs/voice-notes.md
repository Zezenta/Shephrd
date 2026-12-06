# Voice notes

Send a voice note (or an audio file) to an agent's chat and Shephrd transcribes it, echoes the text in the chat with the engine that made it, and sends it to the agent as a prompt. It is never run as a command, but it can answer a [dialog](dialogs.md).

```text
You        (voice note)
Shephrd   🎙️ groq
           add rate limiting to the login endpoint and run the tests
```

## Providers

Every provider with a key is tried, in this order, until one works. Then the local model, if installed.

| Provider | Key | Default model |
|---|---|---|
| OpenAI | `SHEPHRD_OPENAI_API_KEY` or `OPENAI_API_KEY` | `whisper-1` |
| Groq | `SHEPHRD_GROQ_API_KEY` or `GROQ_API_KEY` | `whisper-large-v3-turbo` |
| Mistral | `SHEPHRD_MISTRAL_API_KEY` or `MISTRAL_API_KEY` | `voxtral-mini-latest` |
| Deepgram | `SHEPHRD_DEEPGRAM_API_KEY` or `DEEPGRAM_API_KEY` | `nova-3` |
| ElevenLabs | `SHEPHRD_ELEVENLABS_API_KEY` or `ELEVENLABS_API_KEY` | `scribe_v2` |
| AssemblyAI | `SHEPHRD_ASSEMBLYAI_API_KEY` or `ASSEMBLYAI_API_KEY` | the account's default |
| Gemini | `SHEPHRD_GEMINI_API_KEY`, `GEMINI_API_KEY` or `GOOGLE_API_KEY` | `gemini-2.5-flash` |
| Local | none | `large-v3-turbo`, then `small` |

Groq is a good first choice: fast, accurate and cheap. Setup asks for one provider; add more by hand in `~/.config/herdr/shephrd.env` and restart Shephrd.

## Choosing the order

```bash
SHEPHRD_STT_PROVIDERS=groq,openai,local   # only these, in this order
SHEPHRD_STT_GROQ_MODEL=whisper-large-v3   # another model for one provider
SHEPHRD_STT_OPENAI_MODEL=gpt-4o-transcribe
SHEPHRD_OPENAI_BASE_URL=https://...       # any OpenAI-compatible endpoint
```

A provider that fails or times out (`SHEPHRD_STT_TIMEOUT`, 60 s) is skipped and the next one is tried; the log says why.

## Keeping audio on your machine

```bash
SHEPHRD_STT_PROVIDERS=local
```

With only the local model, no audio leaves your computer. Install it in Shephrd's environment:

```bash
~/.local/share/shephrd/app/.venv/bin/pip install faster-whisper
```

The first voice note downloads the model. It runs in a separate process, uses up to 2 GB of RAM, and is much slower than a provider on a CPU. `SHEPHRD_STT_LOCAL_MODELS` lists the models to try (default `large-v3-turbo,small`) and `SHEPHRD_STT_LOCAL_TIMEOUT` limits each one (600 s).

## Accuracy

- `SHEPHRD_STT_LANGUAGE=es` fixes the language; empty detects it.
- `SHEPHRD_STT_PROMPT` lists words to spell correctly, comma separated. The default holds common programming words (commit, push, pull request, branch, merge, deploy…), which helps when you speak another language and mix in English terms. Add your project's names.

## Retention

Received voice notes and images are deleted after 7 days. `SHEPHRD_MEDIA_RETENTION_DAYS=0` keeps them.
