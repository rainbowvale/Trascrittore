"""Trascrizione locale dei vocali con Whisper su Apple Silicon (MLX).

L'audio non lascia mai il Mac. Il modello viene scaricato una sola volta da Hugging Face
e poi resta in cache (~/.cache/huggingface).
"""
from __future__ import annotations

import json
import logging
import re
import tempfile
import time
import wave
from dataclasses import dataclass
from pathlib import Path

from . import config as C
from . import db as D

log = logging.getLogger("trascrittore.whisper")

SAMPLE_RATE = 16000             # quello che vuole Whisper

# Frasi che Whisper «inventa» sul silenzio o sul rumore di fondo (le ha imparate dai
# sottotitoli dei video). Si scarta un segmento solo se è interamente una di queste.
_HALLUCINATION = re.compile(
    r"^(?:"
    r"sottotitoli\b.*\b(?:amara|qtss|comunit[àa])\b.*"
    r"|sottotitoli (?:e revisione )?a cura di .*"
    r"|(?:grazie|grazie mille|grazie a tutti) per (?:la visione|aver guardato)(?: il video)?"
    r"|iscriviti al canale.*"
    r")[\s.!]*$",
    re.IGNORECASE,
)


# «Grazie» (o «Grazie a tutti») da solo in fondo al vocale: Whisper lo inventa quando gli resta da
# sentire solo un pezzetto di audio. Però si dice anche davvero, quindi prima di toglierlo si
# riascolta la coda insieme a quello che viene prima: se è stato detto, esce anche così.
_THANKS = r"grazie(?: mille| a tutti)?"
_LONE_THANKS = re.compile(rf"\W*{_THANKS}\W*", re.IGNORECASE)
_ENDS_WITH_THANKS = re.compile(rf"\b{_THANKS}\W*$", re.IGNORECASE)
RELISTEN = (6.0, 11.0)          # da quanti secondi prima si riascolta

# Ogni tanto Whisper si inceppa: ripete una parola per mezzo minuto, o scrive solo «.», e il resto
# del vocale si perde. Un tratto così lungo con la voce ma quasi senza parole è sospetto.
STUCK_SECS = 5.0
STUCK_WORDS = 0.8               # parole al secondo; parlando se ne dicono da 2 a 4
# Lettere cirilliche, arabe, giapponesi, cinesi o coreane in un vocale italiano: è un altro inceppamento.
_ALIEN = re.compile(r"[\u0400-\u06ff\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


class WhisperBroken(RuntimeError):
    """Whisper non funziona per nessun file (ffmpeg o modello mancante, GPU): non è colpa dei vocali,
    che restano in coda senza consumare tentativi."""


def clean_segments(segments: list[dict]) -> list[dict]:
    out: list[dict] = []
    for seg in segments:
        text = re.sub(r"\s+", " ", (seg.get("text") or "")).strip()
        if not re.search(r"\w", text) or _HALLUCINATION.match(text):      # solo punteggiatura: niente
            continue
        # ripetizioni a ciclo (stesso segmento 3+ volte di fila): se ne tiene uno
        if len(out) >= 2 and out[-1]["text"] == text and out[-2]["text"] == text:
            continue
        out.append({"start": round(float(seg.get("start", 0)), 2),
                    "end": round(float(seg.get("end", 0)), 2), "text": text})
    return out


def spoken_words(text: str) -> int:
    """Quante parole ci sono, senza contare i giri in cui Whisper si inceppa («ah ah ah ah…»)."""
    words = re.findall(r"\w+", text.lower())
    return sum(1 for i, w in enumerate(words) if len(w) <= 30 and w not in words[max(0, i - 4):i])


def lost_speech(audio, segments: list[dict]) -> float:
    """Secondi in cui si sente la voce ma nella trascrizione non c'è quasi niente."""
    import numpy as np

    x = np.asarray(audio, dtype=np.float32)
    step = SAMPLE_RATE // 20                                       # finestre da 50 ms
    n = len(x) // step
    if n < 20:
        return 0.0
    level = np.sqrt((x[:n * step].reshape(n, step) ** 2).mean(axis=1))
    voice = level > max(0.25 * float(np.percentile(level, 80)), 0.003)
    end = len(x) / SAMPLE_RATE
    spans, prev = [], 0.0
    for s in segments:
        a, b = min(s["start"], end), min(s["end"], end)
        spans.append((prev, a, 0))
        spans.append((a, b, spoken_words(s["text"])))
        prev = max(prev, b)
    spans.append((prev, end, 0))
    long = STUCK_SECS if segments else 1.0
    return sum(float(voice[int(a * 20):int(b * 20)].sum()) / 20 for a, b, words in spans
               if b - a >= long and words / (b - a) < STUCK_WORDS)


class Transcriber:
    def __init__(self, tcfg: dict):
        self.cfg = tcfg
        self.model_ref = tcfg.get("model") or "mlx-community/whisper-large-v3-turbo"
        self._model_dir: str | None = None

    def model_dir(self) -> str:
        if self._model_dir:
            return self._model_dir
        p = Path(self.model_ref).expanduser()
        if p.is_dir():
            self._model_dir = str(p)
            return self._model_dir
        from huggingface_hub import snapshot_download
        try:      # già in cache: nessun accesso alla rete
            self._model_dir = snapshot_download(self.model_ref, local_files_only=True)
        except Exception:  # noqa: BLE001
            log.info("Scarico il modello %s (una sola volta, ~1,6 GB)…", self.model_ref)
            self._model_dir = snapshot_download(self.model_ref)
        return self._model_dir

    def _whisper(self, audio, prompt: bool = True) -> dict:
        import mlx_whisper  # import lento: solo quando serve davvero

        return mlx_whisper.transcribe(
            audio,
            path_or_hf_repo=self.model_dir(),
            language=self.cfg.get("language") or None,
            initial_prompt=(self.cfg.get("initial_prompt") or None) if prompt else None,
            condition_on_previous_text=False,   # evita che un errore si propaghi a cascata
            verbose=None,
        )

    def load(self, path: Path):
        from mlx_whisper.audio import load_audio

        return load_audio(str(path))

    def said_thanks(self, audio, start: float) -> bool:
        """Il «Grazie» che comincia a «start» è stato detto davvero? Si riascolta la coda del vocale."""
        for back in RELISTEN:
            t0 = start - back if start > back else start / 2
            if _ENDS_WITH_THANKS.search(self._whisper(audio[int(t0 * SAMPLE_RATE):]).get("text") or ""):
                return True
        return False

    def _again(self, audio, segments: list[dict]) -> list[dict]:
        """Se Whisper si è inceppato riprova senza il suggerimento dei nomi, che a volte ne è la causa.
        La seconda versione vale solo se recupera davvero il parlato perso: per il resto i nomi e la
        punteggiatura della prima sono migliori."""
        text = " ".join(s["text"] for s in segments)
        lost, alien = lost_speech(audio, segments), bool(_ALIEN.search(text))
        if not alien and lost < (STUCK_SECS / 2 if segments else 1.0):
            return segments
        other = clean_segments(self._whisper(audio, prompt=False).get("segments") or [])
        new = " ".join(s["text"] for s in other)
        had, got = spoken_words(text), spoken_words(new)
        fuller = got - had >= max(5, lost / 2, 0.04 * had) and lost_speech(audio, other) <= lost / 2
        cleaner = alien and got >= 0.6 * had
        if _ALIEN.search(new) or not (fuller or cleaner):
            return segments
        log.info("Whisper si era inceppato: trascrizione rifatta (da %d a %d parole)", had, got)
        return other

    def transcribe(self, path: Path) -> dict:
        audio = self.load(path)
        result = self._whisper(audio)
        segments = self._again(audio, clean_segments(result.get("segments") or []))
        while len(segments) > 1 and _LONE_THANKS.fullmatch(segments[-1]["text"]) \
                and not self.said_thanks(audio, segments[-1]["start"]):
            segments.pop()
        text = " ".join(s["text"] for s in segments).strip()
        return {"text": text, "language": result.get("language"), "segments": segments}

    def self_test(self) -> str | None:
        """Prova Whisper su un secondo di silenzio creato qui: None se funziona, se no il motivo.
        Serve a distinguere un vocale difettoso da un guasto che li fermerebbe tutti."""
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "prova.wav"
            with wave.open(str(sample), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(b"\0\0" * 16000)
            try:
                self.transcribe(sample)
            except Exception as exc:  # noqa: BLE001 — qualunque errore qui vuol dire che Whisper non va
                return str(exc) or type(exc).__name__
        return None


@dataclass
class TranscribeStats:
    done: int = 0
    empty: int = 0
    failed: int = 0
    audio_secs: float = 0.0
    work_secs: float = 0.0
    more: bool = False          # rimasto lavoro (budget di tempo esaurito)

    @property
    def total(self) -> int:
        return self.done + self.empty + self.failed

    def __str__(self) -> str:
        speed = f", {self.audio_secs / self.work_secs:.0f}× tempo reale" if self.work_secs > 0 else ""
        return (f"{self.done} vocali trascritti, {self.empty} senza parlato, {self.failed} non riusciti "
                f"({self.audio_secs / 60:.0f} min di audio in {self.work_secs / 60:.1f} min{speed})")


def pending_count(conn) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM messages WHERE transcript_status = 'pending' AND media_status = 'downloaded'"
    ).fetchone()[0]


def run_pending(conn, cfg: dict, *, budget_secs: float | None = None, limit: int | None = None,
                transcriber: Transcriber | None = None) -> TranscribeStats:
    tcfg = cfg["transcription"]
    max_attempts = int(tcfg.get("max_attempts") or 3)
    tr = transcriber or Transcriber(tcfg)
    stats = TranscribeStats()
    # tentativi finiti senza un esito: il programma si è chiuso più volte sullo stesso file
    stats.failed += conn.execute(
        "UPDATE messages SET transcript_status = 'failed', "
        "transcript_error = 'il programma si è chiuso più volte durante la trascrizione' "
        "WHERE transcript_status = 'pending' AND media_status = 'downloaded' AND transcript_attempts >= ?",
        (max_attempts,)).rowcount
    conn.commit()
    rows = conn.execute(
        "SELECT chat_id, id, day, time, kind, media_path, media_duration, transcript_attempts "
        "FROM messages WHERE transcript_status = 'pending' AND media_status = 'downloaded' "
        "ORDER BY ts, id").fetchall()
    if not rows:
        return stats
    log.info("Vocali da trascrivere: %d", len(rows))
    t_start = time.monotonic()
    for i, r in enumerate(rows, 1):
        if (budget_secs is not None and time.monotonic() - t_start > budget_secs) or \
           (limit is not None and i > limit):
            stats.more = True
            break
        path = C.DATA_DIR / r["media_path"]
        key = (r["chat_id"], r["id"])
        if not path.exists():   # file sparito: lo si riscarica al prossimo giro
            conn.execute("UPDATE messages SET media_status = 'pending', media_attempts = 0, media_path = NULL "
                         "WHERE chat_id = ? AND id = ?", key)
            conn.commit()
            continue
        t0 = time.monotonic()
        # il tentativo si conta prima: se il programma muore su questo file, non ci riprova per sempre
        attempts = (r["transcript_attempts"] or 0) + 1
        conn.execute("UPDATE messages SET transcript_attempts = ? WHERE chat_id = ? AND id = ?", (attempts, *key))
        conn.commit()
        try:
            res = tr.transcribe(path)
            elapsed = time.monotonic() - t0
            status = "done" if res["text"] else "empty"
            conn.execute(
                "UPDATE messages SET transcript = ?, transcript_status = ?, transcript_model = ?, "
                "transcript_lang = ?, transcript_segments = ?, transcript_error = NULL, "
                "transcribed_at = ?, " + D.REVIEW_RESET + " "
                "WHERE chat_id = ? AND id = ?",
                (res["text"], status, tr.model_ref, res["language"],
                 json.dumps(res["segments"], ensure_ascii=False), D.now_iso(), *key))
            conn.commit()
            dur = float(r["media_duration"] or 0)
            stats.audio_secs += dur
            stats.work_secs += elapsed
            if status == "done":
                stats.done += 1
            else:
                stats.empty += 1
            if i == 1 or i % 25 == 0 or i == len(rows):
                log.info("[%d/%d] %s %s — %ds di audio in %.1fs", i, len(rows), r["day"], r["time"][:5],
                         dur, elapsed)
        except Exception as exc:  # noqa: BLE001 — un file difettoso non ferma gli altri
            problem = tr.self_test()
            if problem is not None:            # non va con nessun file: ci si ferma, senza contare il tentativo
                conn.execute("UPDATE messages SET transcript_attempts = ?, transcript_error = ? "
                             "WHERE chat_id = ? AND id = ?", (attempts - 1, str(exc)[:500], *key))
                conn.commit()
                raise WhisperBroken(f"Whisper non funziona: {problem[:300]}") from exc
            final = attempts >= max_attempts
            conn.execute(
                "UPDATE messages SET transcript_attempts = ?, transcript_error = ?, transcript_status = ? "
                "WHERE chat_id = ? AND id = ?",
                (attempts, str(exc)[:500], "failed" if final else "pending", *key))
            conn.commit()
            if final:
                stats.failed += 1
            log.warning("Trascrizione del messaggio %s (%s) non riuscita: %s", r["id"], r["day"], exc)
    return stats
