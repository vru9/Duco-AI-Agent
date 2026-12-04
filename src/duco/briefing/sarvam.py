"""Sarvam AI client: text-to-speech (bulbul) and translation, with retries and WAV stitching."""
from __future__ import annotations

import base64
import io
import re
import wave
from pathlib import Path

import httpx
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential

BASE_URL = "https://api.sarvam.ai"
TTS_MODEL = "bulbul:v3"
TTS_CHAR_LIMIT = 2500
CHUNK_CHARS = 1200
SAMPLE_RATE = 22050
TRANSLATE_MODEL = "sarvam-translate:v1"
TRANSLATE_CHUNK_CHARS = 900
SPEAKERS = {"en-IN": "priya", "hi-IN": "priya"}

_SENTENCE_END = re.compile(r"(?<=[.!?।])\s+")


class SarvamError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, SarvamError):
        return exc.status is not None and (exc.status == 429 or exc.status >= 500)
    return isinstance(exc, httpx.TransportError)


def chunk_text(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """Pack whole sentences into chunks of at most ``limit`` characters; split oversize sentences on spaces."""
    pieces: list[str] = []
    for sentence in _SENTENCE_END.split(text.strip()):
        sentence = sentence.strip()
        while len(sentence) > limit:
            cut = sentence.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if sentence:
            pieces.append(sentence)
    chunks: list[str] = []
    for piece in pieces:
        if chunks and len(chunks[-1]) + 1 + len(piece) <= limit:
            chunks[-1] = f"{chunks[-1]} {piece}"
        else:
            chunks.append(piece)
    return chunks


def concat_wavs(wavs: list[bytes], path: Path) -> float:
    """Concatenate WAV byte strings into ``path``; returns duration in seconds."""
    params = None
    frames: list[bytes] = []
    for data in wavs:
        with wave.open(io.BytesIO(data)) as w:
            p = (w.getnchannels(), w.getsampwidth(), w.getframerate())
            if params is None:
                params = p
            elif p != params:
                raise SarvamError(f"WAV chunk format mismatch: {p} != {params}")
            frames.append(w.readframes(w.getnframes()))
    if params is None:
        raise SarvamError("no audio to write")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(params[0])
        out.setsampwidth(params[1])
        out.setframerate(params[2])
        for f in frames:
            out.writeframes(f)
    total = sum(len(f) for f in frames) // (params[0] * params[1])
    return round(total / params[2], 2)


class SarvamClient:
    def __init__(self, api_key: str, *, transport: httpx.BaseTransport | None = None, timeout: float = 60.0,
                 max_attempts: int = 3, wait=None, trace=None) -> None:
        if not api_key:
            raise SarvamError("No Sarvam API key configured")
        self._http = httpx.Client(base_url=BASE_URL, transport=transport,
                                  timeout=httpx.Timeout(timeout, connect=10.0),
                                  headers={"api-subscription-key": api_key})
        self._max_attempts = max_attempts
        self._wait = wait if wait is not None else wait_exponential(multiplier=1, min=1, max=8)
        self._trace = trace

    def _post(self, path: str, body: dict) -> dict:
        def before_sleep(state) -> None:
            if self._trace:
                exc = state.outcome.exception()
                self._trace.emit("briefing", "retry", f"Sarvam {path} retry {state.attempt_number}",
                                 status=getattr(exc, "status", None), error=type(exc).__name__)

        for attempt in Retrying(retry=retry_if_exception(_retryable), stop=stop_after_attempt(self._max_attempts),
                                wait=self._wait, before_sleep=before_sleep, reraise=True):
            with attempt:
                resp = self._http.post(path, json=body)
                if resp.status_code != 200:
                    raise SarvamError(f"Sarvam {path} HTTP {resp.status_code}: {resp.text[:200]}", resp.status_code)
                return resp.json()
        raise SarvamError("unreachable")

    def tts(self, text: str, language: str, *, speaker: str | None = None) -> bytes:
        if len(text) > TTS_CHAR_LIMIT:
            raise SarvamError(f"TTS text exceeds {TTS_CHAR_LIMIT} characters")
        body = {"text": text, "target_language_code": language, "model": TTS_MODEL,
                "speaker": speaker or SPEAKERS.get(language, "priya"), "speech_sample_rate": SAMPLE_RATE}
        data = self._post("/text-to-speech", body)
        audios = data.get("audios") or []
        if not audios:
            raise SarvamError("TTS response had no audio")
        return b"".join(base64.b64decode(a) for a in audios[:1])

    def synthesize(self, text: str, language: str, path: Path, *, limit: int = CHUNK_CHARS) -> tuple[float, int]:
        """TTS each sentence chunk and stitch into one WAV. Returns (duration_s, chunks)."""
        chunks = chunk_text(text, limit)
        wavs = []
        for i, chunk in enumerate(chunks, start=1):
            if self._trace:
                self._trace.emit("briefing", "tool_call", f"Sarvam TTS {language} chunk {i}/{len(chunks)}",
                                 endpoint="/text-to-speech", model=TTS_MODEL, chars=len(chunk))
            wavs.append(self.tts(chunk, language))
        return concat_wavs(wavs, path), len(chunks)

    def translate(self, text: str, source: str, target: str) -> str:
        out = []
        for chunk in chunk_text(text, TRANSLATE_CHUNK_CHARS):
            if self._trace:
                self._trace.emit("briefing", "tool_call", f"Sarvam translate {source}->{target}",
                                 endpoint="/translate", model=TRANSLATE_MODEL, chars=len(chunk))
            data = self._post("/translate", {"input": chunk, "source_language_code": source,
                                             "target_language_code": target, "model": TRANSLATE_MODEL})
            out.append(data.get("translated_text") or "")
        return " ".join(out)

    def close(self) -> None:
        self._http.close()
