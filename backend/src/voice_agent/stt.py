import importlib.util
import os
import tempfile
from pathlib import Path
from typing import Protocol


class TranscriberProtocol(Protocol):
    def transcribe_file(self, audio_path: str | Path, language: str | None = None) -> str:
        ...

    def transcribe_bytes(self, audio_bytes: bytes, suffix: str = ".wav", language: str | None = None) -> str:
        ...


def is_faster_whisper_installed() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


class FasterWhisperTranscriber:
    def __init__(self, model_size: str = "small", device: str = "auto") -> None:
        self.model_size = model_size
        self.device = device
        self._model = None

    def is_available(self) -> bool:
        return is_faster_whisper_installed()

    def _load_model(self):
        if self._model is None:
            if not is_faster_whisper_installed():
                raise RuntimeError(
                    "faster-whisper is not installed. Install optional audio deps with: pip install -e '.[audio]'"
                )
            from faster_whisper import WhisperModel

            self._model = WhisperModel(self.model_size, device=self.device)
        return self._model

    def transcribe_file(self, audio_path: str | Path, language: str | None = None) -> str:
        model = self._load_model()
        lang_code = None
        if language and language.lower() != "unknown":
            lang_code = language.split("-", 1)[0].lower()
        kwargs = {"vad_filter": True}
        if lang_code:
            kwargs["language"] = lang_code
        segments, _info = model.transcribe(str(audio_path), **kwargs)
        return " ".join(segment.text.strip() for segment in segments).strip()

    def transcribe_bytes(self, audio_bytes: bytes, suffix: str = ".wav", language: str | None = None) -> str:
        if not audio_bytes:
            raise ValueError("Audio payload is empty.")
        safe_suffix = suffix if suffix.startswith(".") else f".{suffix}"
        with tempfile.NamedTemporaryFile(suffix=safe_suffix, delete=False) as temp_file:
            temp_file.write(audio_bytes)
            temp_path = Path(temp_file.name)
        try:
            return self.transcribe_file(temp_path, language=language)
        finally:
            temp_path.unlink(missing_ok=True)


def create_transcriber() -> FasterWhisperTranscriber:
    return FasterWhisperTranscriber(
        model_size=os.getenv("WHISPER_MODEL", "small"),
        device=os.getenv("WHISPER_DEVICE", "auto"),
    )
