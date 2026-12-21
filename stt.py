"""Распознавание свободной речи: Whisper large-v3-turbo локально (видеокарта, иначе процессор)."""
import logging
import os
import site
import sys
from pathlib import Path

import re

import numpy as np

log = logging.getLogger("jarvis")
MODEL_DIR = Path(__file__).resolve().parent / "models" / "whisper-large-v3-turbo"
# Подсказка словаря: Whisper чаще пишет нужные слова правильно
PROMPT = ("Джарвис, открой Chrome. Открой Telegram. Громкость 30. Яркость 70. Поставь яркость экранов на ноль. Яркость на минимум. Выключи подсветку. "
          "Вентиляторы на максимум. Напомни через 10 минут выпить воды. Перезагрузи ноутбук. Гибернация.")


# Whisper «слышит» эти фразы в тишине и шуме: он учился на видео с такими титрами
HALLUCINATIONS = re.compile(
    r"субтитр|dimatorzok|продолжение следует|спасибо за просмотр|подписывайтесь|ставьте лайк|"
    r"редактор|корректор|amara\.org|до новых встреч|thanks for watching", re.I)


def is_hallucination(text: str) -> bool:
    return bool(HALLUCINATIONS.search(text))


def _add_cuda_dlls() -> None:
    # cuBLAS и cuDNN ставятся pip-пакетами nvidia-*; Windows сама их не найдёт
    for base in site.getsitepackages() + [os.path.join(sys.prefix, "Lib", "site-packages")]:
        for bin_dir in Path(base, "nvidia").glob("*/bin"):
            os.add_dll_directory(str(bin_dir))
            os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ["PATH"]


class Transcriber:
    def __init__(self):
        from faster_whisper import WhisperModel
        _add_cuda_dlls()
        self._name = None
        try:
            self.model = WhisperModel(str(MODEL_DIR), device="cuda", compute_type="float16")
            self.transcribe(np.zeros(16000, np.float32))  # прогрев и проверка CUDA
            self.device = "cuda"
        except Exception as e:
            log.warning("Видеокарта недоступна для Whisper (%r), работаю на процессоре", e)
            self.model = WhisperModel(str(MODEL_DIR), device="cpu", compute_type="int8")
            self.device = "cpu"

    def name_score(self, audio: np.ndarray) -> float:
        """Насколько начало записи звучит как «Джарвис» (средний логарифм вероятности, 0 — точно оно)."""
        if self._name is None:
            from faster_whisper.tokenizer import Tokenizer
            tokenizer = Tokenizer(self.model.hf_tokenizer, True, task="transcribe", language="ru")
            self._name = (tokenizer.sot_sequence, tokenizer.encode(" Джарвис"))
        sot, name = self._name
        features = self.model.feature_extractor(audio)[:, :3000]
        frames = features.shape[1]
        encoded = self.model.encode(np.pad(features, ((0, 0), (0, 3000 - frames))))
        result = self.model.model.align(encoded, sot, [name], [max(frames, 10)])[0]
        return float(np.mean(np.log(np.maximum(result.text_token_probs[:len(name)], 1e-9))))

    def transcribe(self, audio: np.ndarray, prompt: str | None = None) -> str:
        """audio: float32, 16 кГц, моно. prompt — подсказка словаря (по умолчанию общие команды)."""
        segments, _ = self.model.transcribe(
            audio, language="ru", beam_size=5, initial_prompt=prompt or PROMPT,
            condition_on_previous_text=False, vad_filter=False, without_timestamps=True)
        kept = []
        for s in segments:
            # речи почти нет и модель не уверена — это шум, а не слова
            if s.no_speech_prob > 0.6 and s.avg_logprob < -0.7:
                continue
            if is_hallucination(s.text):
                continue
            kept.append(s.text.strip())
        return " ".join(kept).strip()
