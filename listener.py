"""Микрофон → Vosk ловит «Джарвис» (офлайн, быстро) → VAD отрезает фразу → Whisper распознаёт."""
import collections
import difflib
import json
import logging
import queue
import threading

import numpy as np
import webrtcvad
from vosk import KaldiRecognizer, Model

from assistant import Assistant
from intents import normalize

log = logging.getLogger("jarvis")
RATE = 16000
FRAME = 480                    # 30 мс для VAD
GRAMMAR = ["джарвис", "отмена", "стоп", "нет", "да", "[unk]"]
PREROLL_SECONDS = 2.0          # сколько звука до срабатывания «Джарвис» взять в запись
END_SILENCE = 1.2              # пауза, после которой смотрим, договорил ли человек
END_SILENCE_SHORT = 0.8        # то же для «да/нет» и пока имя не подтверждено
MAX_PHRASE = 30.0
MIN_SPEECH = 0.3               # меньше 0,3 с речи — не команда
CHECK_AFTER = 0.45             # через сколько после Vosk перепроверить имя через Whisper
NAME_PROMPT = "Джарвис."
NAME_SCORE = -2.7              # похожесть звука на «Джарвис»: на записях имя выше, посторонние слова ниже −2,9


def similarity(word: str) -> float:
    return max(difflib.SequenceMatcher(None, word, name).ratio() for name in ("джарвис", "jarvis"))


def is_name(word: str) -> bool:
    """Обращение «Джарвис» и близкие ослышки. «Джарвиса», «Джарвису» — разговор о нём, а не с ним."""
    word = word.strip(".:%-")
    return word.endswith(("с", "з", "s")) and similarity(word) >= 0.8


def only_mentioned(text: str) -> bool:
    """О Джарвисе говорят в третьем лице: «доделал Джарвиса»."""
    words = [w.strip(".:%-") for w in normalize(text).split()]
    return not any(map(is_name, words)) and any(
        len(w) > 6 and w[-1] in "ауеыом" and (is_name(w[:-1]) or is_name(w[:-2])) for w in words)


def is_addressed(text: str) -> bool:
    return any(is_name(w) for w in normalize(text).split())


def command_text(text: str, named: bool = False) -> str:
    """Команда после имени. named: имя точно прозвучало, даже если записано как «рарвис» или «горбис»."""
    words = normalize(text).split()
    last = max((i for i, w in enumerate(words) if is_name(w)), default=-1)
    if last < 0 and named and words:
        best = max(range(len(words)), key=lambda i: similarity(words[i].strip(".")))
        if similarity(words[best].strip(".")) >= 0.6:
            last = best
        elif similarity(words[0].strip(".")) >= 0.4:
            last = 0
    return " ".join(words[last + 1:]).strip(" .")


class Capture:
    """Одна запись. Не прерывается на распознавание: слова, сказанные в это время, не теряются."""

    def __init__(self, frames: list[bytes], needs_name: bool, window_until: float = 0.0):
        self.frames, self.needs_name = frames, needs_name
        self.verified = not needs_name      # имя подтверждено (или не требуется)
        self.window_until = window_until
        self.trigger = len(frames)          # кадр, на котором Vosk услышал имя
        self.speech_frames = self.new_frames = 0
        self.looked_at = -1                 # сколько речи было, когда смотрели в прошлый раз
        self.silence = 0.0
        self.closed = False

    def audio(self) -> np.ndarray:
        return np.frombuffer(b"".join(self.frames), np.int16).astype(np.float32) / 32768


class Listener:
    def __init__(self, model: Model, assistant: Assistant, transcribe, name_score=None):
        self.assistant, self.transcribe, self.name_score = assistant, transcribe, name_score
        self.rec = KaldiRecognizer(model, RATE, json.dumps(GRAMMAR, ensure_ascii=False))
        self.vad = webrtcvad.Vad(2)
        self.preroll = collections.deque(maxlen=int(PREROLL_SECONDS * RATE / FRAME))
        self.pending_bytes = b""
        self.capture: Capture | None = None   # идёт запись фразы
        self.jobs: queue.Queue[tuple] = queue.Queue()
        threading.Thread(target=self._worker, daemon=True).start()

    # Вход: куски по 125 мс
    def feed(self, block: bytes) -> None:
        self.pending_bytes += block
        while len(self.pending_bytes) >= FRAME * 2:
            frame, self.pending_bytes = self.pending_bytes[:FRAME * 2], self.pending_bytes[FRAME * 2:]
            self._frame(frame)
        self.assistant.tick()

    def _frame(self, frame: bytes) -> None:
        if self.capture is not None and self.capture.closed:
            self.capture = None
        if self.capture is not None:
            self._capture_frame(frame)
            return
        self.preroll.append(frame)
        if self.rec.AcceptWaveform(frame):
            words = json.loads(self.rec.Result())["text"].split()
        else:
            words = json.loads(self.rec.PartialResult())["partial"].split()
        if "джарвис" in words:
            self._start_capture(with_preroll=True)   # пока молча: имя ещё не подтверждено
        elif words and self.assistant.cancel_words(" ".join(words), allow_yes=False):  # «да» — только через Whisper
            self.rec.Reset()
        elif self.assistant.listening and self.vad.is_speech(frame, RATE):
            self._start_capture(with_preroll=False)   # команда после отдельного «Джарвис»

    def _start_capture(self, with_preroll: bool) -> None:
        frames = list(self.preroll) if with_preroll else list(self.preroll)[-10:]
        # В окне после подтверждённого «Джарвис» имя повторять не нужно
        needs_name = with_preroll and not self.assistant.listening
        self.capture = Capture(frames, needs_name, self.assistant.listen_until)
        self.preroll.clear()
        self.rec.Reset()

    def _capture_frame(self, frame: bytes) -> None:
        cap = self.capture
        cap.frames.append(frame)
        cap.new_frames += 1
        if self.vad.is_speech(frame, RATE):
            cap.silence = 0.0
            cap.speech_frames += 1
            if cap.verified and cap.speech_frames * FRAME / RATE >= MIN_SPEECH:
                self.assistant.keep_listening()
        else:
            cap.silence += FRAME / RATE
        if cap.needs_name and cap.new_frames == round(CHECK_AFTER * RATE / FRAME):
            self.jobs.put(("check", cap, cap.audio(), "", 0))
        limit = END_SILENCE if cap.verified and not self.assistant.ask else END_SILENCE_SHORT
        full = len(cap.frames) * FRAME / RATE >= MAX_PHRASE
        if full or (cap.silence >= limit and cap.speech_frames != cap.looked_at):
            cap.looked_at = cap.speech_frames
            if not cap.needs_name and cap.speech_frames * FRAME / RATE < MIN_SPEECH:
                self.capture = None    # щелчок или шум; окно ожидания остаётся прежним
                return
            self.jobs.put(("phrase", cap, cap.audio(), self.assistant.stt_prompt(), cap.speech_frames))
            if full:
                self.capture = None
        elif cap.verified and not self.assistant.listening:
            self.capture = None        # назвали имя, но команды так и не было

    def _worker(self) -> None:
        while True:
            job = self.jobs.get()
            try:
                self._process(*job)
            except Exception:
                log.exception("Не удалось обработать фразу")
                job[1].closed = True
                if job[1].verified:
                    self.assistant.show("error", "Ошибка распознавания")

    def _has_name(self, audio: np.ndarray, trigger: int) -> bool:
        if self.name_score is not None:
            starts = {0, self._speech_start(audio, trigger)}
            if max(self.name_score(audio[start:]) for start in starts) >= NAME_SCORE:
                return True
        return is_addressed(self.transcribe(audio, NAME_PROMPT))

    @staticmethod
    def _speech_start(audio: np.ndarray, trigger: int) -> int:
        """Начало слитного куска речи, в котором сработал Vosk: обращение обычно следует за паузой."""
        frames = [(audio[i:i + FRAME] * 32768).astype(np.int16).tobytes()
                  for i in range(0, len(audio) - FRAME + 1, FRAME)]
        vad = webrtcvad.Vad(2)             # свой: self.vad занят потоком микрофона
        speech = [vad.is_speech(f, RATE) for f in frames]
        i, quiet = min(trigger, len(frames)), 0
        while i > 0 and quiet < 8:
            i -= 1
            quiet = 0 if speech[i] else quiet + 1 if any(speech[i:trigger]) else 0
        return i * FRAME

    def _process(self, kind: str, cap: Capture, audio: np.ndarray, prompt: str, speech: int) -> None:
        if cap.closed:
            return
        if kind == "check":
            if self._has_name(audio, cap.trigger):
                cap.verified = True
                self.assistant.wake()
            return
        if not cap.verified:
            if not self._has_name(audio, cap.trigger):
                log.info("Имя не подтвердилось, фраза пропущена")   # чужой разговор в журнал не пишем
                cap.closed = True
                return
            cap.verified = True
            self.assistant.wake()
        raw = self.transcribe(audio, prompt)
        if cap.speech_frames > speech + 3:
            return      # человек продолжил говорить: дослушаем и распознаем всё целиком
        if cap.needs_name and only_mentioned(raw):
            log.info("Джарвиса упомянули, но не обратились к нему")
            self.assistant.stop_listening()
            cap.closed = True
            return
        named = cap.needs_name or is_addressed(raw)
        text = command_text(raw, named)
        log.info("Whisper: %s → %s", raw, text)
        if self.assistant.ask and not named:
            # Ждём «да/нет»: посторонняя фраза без имени не должна стать командой
            ask = self.assistant.ask
            if not self.assistant.answer(text) and self.assistant.ask is ask:
                self.assistant.show("pending", f"{ask.question} Скажите «да, выполняй» или «нет»")
            cap.closed = True
        elif text:
            self.assistant.listen_until = 0.0
            cap.closed = True
            self.assistant.command(text, follow_up=not named)
        elif named:
            self.assistant.wake()            # пока только «Джарвис»: запись продолжается, ждём команду
        else:
            self.assistant.resume(cap.window_until)   # шум: окно не продлеваем
            cap.closed = True
