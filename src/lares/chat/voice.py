"""Voice for Lares chat, entirely on this Mac.

- Listening: the phone records and converts to 16 kHz WAV in the page; the Mac transcribes it with a
  local whisper.cpp server on 127.0.0.1 (`[chat] whisper_url`). The browser's own speech recognition
  isn't used, because it can send audio to a server. Audio is never stored.
- Speaking: replies are turned into audio by macOS's `say` command (its built-in voices) and converted
  with `afconvert`; the phone just plays the file.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # noqa: S404 - fixed macOS tools, list arguments, no shell
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import httpx

from ..textsafe import strip_invisible

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
MAX_WAV_BYTES = 16_000_000  # about 8 minutes of 16 kHz mono 16-bit audio
MAX_SPEAK_CHARS = 4000
VOICE_NAME = re.compile(r"^[A-Za-z][A-Za-z ()'.-]{0,40}$")


class VoiceError(RuntimeError):
    pass


def check_wav(data: bytes) -> None:
    if len(data) > MAX_WAV_BYTES:
        raise VoiceError("that recording is too long (about 8 minutes at most)")
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise VoiceError("expected a WAV recording")


class Whisper:
    """A local whisper.cpp server (`whisper-server --host 127.0.0.1 --port 8178 -m <model>`)."""

    def __init__(self, base_url: str, transport: httpx.BaseTransport | None = None):
        u = urlparse(base_url)
        if u.scheme != "http" or u.hostname not in LOOPBACK or u.username:
            raise VoiceError("voice input only uses a whisper server on this Mac (http://127.0.0.1:...)")
        self.base = base_url.rstrip("/")
        self.http = httpx.Client(transport=transport, timeout=120, follow_redirects=False)

    def transcribe(self, wav: bytes) -> str:
        check_wav(wav)
        try:
            r = self.http.post(f"{self.base}/inference", files={"file": ("audio.wav", wav, "audio/wav")},
                               data={"response_format": "json", "temperature": "0"})
        except httpx.HTTPError:
            raise VoiceError("couldn't reach the whisper server on this Mac") from None
        if r.status_code != 200:
            raise VoiceError(f"the whisper server returned HTTP {r.status_code}")
        try:
            body = r.json()
        except ValueError:
            body = {"text": r.text}
        text = body.get("text") if isinstance(body, dict) else None
        if text is None and isinstance(body, dict) and isinstance(body.get("transcription"), list):
            text = " ".join(str(s.get("text", "")) for s in body["transcription"] if isinstance(s, dict))
        return " ".join(strip_invisible(str(text or ""), 20_000).split())


def speakable(text: str) -> str:
    """Plain words for `say`: no Markdown symbols, no `[[...]]` speech commands."""
    t = strip_invisible(text, MAX_SPEAK_CHARS * 2)
    t = re.sub(r"```.*?```", " (code omitted) ", t, flags=re.S)
    t = t.replace("[[", " ").replace("]]", " ")
    t = re.sub(r"[*_#`>|]+", " ", t)
    return " ".join(t.split())[:MAX_SPEAK_CHARS]


class MacSpeaker:
    def __init__(self, voice: str = ""):
        if voice and not VOICE_NAME.match(voice):
            raise VoiceError("[chat] voice must be a macOS voice name, like 'Samantha'")
        self.voice = voice

    @staticmethod
    def available() -> bool:
        return bool(shutil.which("say") and shutil.which("afconvert"))

    def speak(self, text: str) -> bytes:
        """AAC audio (.m4a) of the text, made by macOS on this Mac."""
        words = speakable(text)
        if not words:
            raise VoiceError("nothing to say")
        if not self.available():
            raise VoiceError("spoken replies need macOS (`say` and `afconvert`)")
        with tempfile.TemporaryDirectory(prefix="lares-say-") as d:
            src, aiff, m4a = Path(d) / "text.txt", Path(d) / "speech.aiff", Path(d) / "speech.m4a"
            src.write_text(words, encoding="utf-8")
            cmd = ["say", "-o", str(aiff), "-f", str(src)] + (["-v", self.voice] if self.voice else [])
            try:
                subprocess.run(cmd, check=True, timeout=120, capture_output=True)  # noqa: S603
                subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", str(aiff), str(m4a)],  # noqa: S603, S607
                               check=True, timeout=120, capture_output=True)
            except (subprocess.SubprocessError, OSError):
                raise VoiceError("macOS couldn't make the audio") from None
            return m4a.read_bytes()
