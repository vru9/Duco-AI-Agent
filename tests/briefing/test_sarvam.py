import json
import wave

import httpx
import pytest
from tenacity import wait_none

from duco.briefing.sarvam import SarvamClient, SarvamError, chunk_text, concat_wavs

from .conftest import make_wav, sarvam_handler


def client(handler, trace=None, attempts=3):
    return SarvamClient("test-key", transport=httpx.MockTransport(handler), wait=wait_none(),
                        max_attempts=attempts, trace=trace)


def test_chunking_respects_limit_and_sentences():
    text = "First sentence here. Second one is a bit longer! Third? " + "word " * 80
    chunks = chunk_text(text, limit=50)
    assert all(len(c) <= 50 for c in chunks)
    assert chunks[0] == "First sentence here. Second one is a bit longer!"
    assert " ".join(chunks).split() == text.split()


def test_chunking_hindi_danda():
    chunks = chunk_text("पहला वाक्य। दूसरा वाक्य।", limit=12)
    assert chunks == ["पहला वाक्य।", "दूसरा वाक्य।"]


def test_concat_wavs(tmp_path):
    path = tmp_path / "out.wav"
    duration = concat_wavs([make_wav(22050), make_wav(11025)], path)
    assert duration == 1.5
    with wave.open(str(path)) as w:
        assert w.getnframes() == 33075
    with pytest.raises(SarvamError):
        concat_wavs([make_wav(), make_wav(rate=16000)], tmp_path / "bad.wav")


def test_tts_success_request_shape(tmp_path):
    handler, calls = sarvam_handler()
    duration, chunks = client(handler).synthesize("Hello there. How are you?", "en-IN", tmp_path / "a.wav", limit=15)
    assert chunks == 2 and duration == 0.2
    req = calls[0]
    assert req.url == "https://api.sarvam.ai/text-to-speech"
    assert req.headers["api-subscription-key"] == "test-key"
    body = json.loads(req.content)
    assert body["target_language_code"] == "en-IN" and body["model"] == "bulbul:v3" and body["text"] == "Hello there."


def test_retry_on_429_then_success(trace):
    handler, calls = sarvam_handler([429, 503])
    audio = client(handler, trace=trace).tts("Hello.", "en-IN")
    assert audio.startswith(b"RIFF") and len(calls) == 3
    assert [e.kind for e in trace.events].count("retry") == 2


def test_no_retry_on_400():
    handler, calls = sarvam_handler([400])
    with pytest.raises(SarvamError):
        client(handler).tts("Hello.", "en-IN")
    assert len(calls) == 1


def test_gives_up_after_max_attempts():
    handler, calls = sarvam_handler([500, 500, 500, 500])
    with pytest.raises(SarvamError):
        client(handler, attempts=3).tts("Hello.", "en-IN")
    assert len(calls) == 3


def test_translate():
    handler, calls = sarvam_handler(translate=lambda s: s.replace("pays", "देता है"))
    assert client(handler).translate("{{X}} pays.", "en-IN", "hi-IN") == "{{X}} देता है."
    assert json.loads(calls[0].content)["target_language_code"] == "hi-IN"
