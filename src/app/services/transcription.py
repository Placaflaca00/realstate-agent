"""Voice messages to text with Whisper running on our own server (faster-whisper). No audio leaves the machine and
there is no per-minute cost. The model (~460 MB for "small") is downloaded once to ~/.cache/huggingface."""
import asyncio
import io
import logging
import threading

from ..core.config import settings

logger = logging.getLogger(__name__)


BASE_PROMPT = "Hola. Inmobiliaria en Paraguay: casa, departamento, terreno, alquiler, guaraníes, dólares."
MAX_PLACES_IN_PROMPT = 40  # Whisper reads only ~220 tokens of prompt


class Transcriber:
    def __init__(self, model_size: str = settings.whisper_model, compute_type: str = settings.whisper_compute_type):
        self.model_size, self.compute_type = model_size, compute_type
        self._model = None
        self.prompt = BASE_PROMPT
        self._lock = threading.Lock()  # one transcription at a time: Whisper already uses all CPU cores

    def _load(self):
        if self._model is None:
            from faster_whisper import WhisperModel  # heavy import, only when audio is actually used
            self._model = WhisperModel(self.model_size, device="cpu", compute_type=self.compute_type)
            logger.info("whisper model %s loaded", self.model_size)
        return self._model

    def set_places(self, places: list[str]) -> None:
        """Names of our cities and neighborhoods: measured, they fix "Paraná Contra y Club" -> "Paraná Country Club"."""
        names = list(dict.fromkeys(p for p in places if p))[:MAX_PLACES_IN_PROMPT]
        self.prompt = BASE_PROMPT + (" " + ", ".join(names) + "." if names else "")

    def warm_up(self) -> None:
        with self._lock:
            self._load()

    def _transcribe(self, data: bytes) -> str:
        with self._lock:
            # beam_size=5: measured on test audios, beam 1 turned "Hola" into "En la escuela"; ~2 s for 6 s of audio.
            segments, _ = self._load().transcribe(io.BytesIO(data), language="es", vad_filter=True, beam_size=5,
                                                  initial_prompt=self.prompt)
            return " ".join(segment.text.strip() for segment in segments).strip()

    async def transcribe(self, data: bytes) -> str:
        """Empty string when nothing could be understood (silence, noise, unreadable file)."""
        try:
            return await asyncio.to_thread(self._transcribe, data)
        except Exception:  # a broken audio file must not take down the bot
            logger.exception("transcription failed")
            return ""
