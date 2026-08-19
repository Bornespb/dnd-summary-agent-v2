#!/usr/bin/env python3
"""Транскрипция аудио сессии: faster-whisper + диаризация pyannote (через whisperx).

Для каждого аудиофайла в папке сессии создаёт:
  raw_<имя>.txt     — транскрипт: [таймкод] СПИКЕР: текст
  review_<имя>.txt  — сегменты с низкой уверенностью (для точечной ручной проверки)

Первый запуск скачает модель faster-whisper large-v3 (~3 ГБ) и pyannote (~1 ГБ).

Использование:
  python scripts/transcribe.py 27_06_26
  python scripts/transcribe.py 27_06_26 --model large-v3 --min-speakers 6 --max-speakers 8
  python scripts/transcribe.py 27_06_26 --no-diarize   # пропустить диаризацию
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from common import (
    build_initial_prompt,
    discover_audio,
    fmt_ts,
    load_glossary,
    load_speaker_mapping,
    render_speaker,
)

LOW_CONF_THRESHOLD = 0.45


def transcribe(
    audio_path: Path, model_size: str, compute_type: str, initial_prompt: str
) -> list[dict]:
    """Возвращает список слов [{start, end, word, prob}]."""
    from faster_whisper import WhisperModel

    print(f"  загрузка модели {model_size} ({compute_type})…", file=sys.stderr)
    model = WhisperModel(model_size, device="cpu", compute_type=compute_type)
    segments, _info = model.transcribe(
        str(audio_path),
        language="ru",
        beam_size=5,
        initial_prompt=initial_prompt,
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        condition_on_previous_text=True,
    )
    words: list[dict] = []
    for seg in segments:
        for w in seg.words or []:
            words.append(
                {
                    "start": float(w.start),
                    "end": float(w.end),
                    "word": w.word,
                    "prob": float(w.probability),
                }
            )
    return words


def diarize(
    audio_path: Path, token: str, model_name: str, min_speakers: int, max_speakers: int
) -> list[dict]:
    """Возвращает реплики спикеров [{start, end, speaker}].

    whisperx.diarize сам предзагружает аудио в память — это обходит несовместимость
    torchcodec/FFmpeg в pyannote 4.x на macOS.
    """
    from whisperx.diarize import DiarizationPipeline

    pipe = DiarizationPipeline(model_name=model_name, token=token or None, device="cpu")
    result = pipe(str(audio_path), min_speakers=min_speakers, max_speakers=max_speakers)
    return diarization_to_turns(result)


def diarization_to_turns(result) -> list[dict]:
    """Нормализует результат диаризации (DataFrame / Annotation / список) в список ходов."""
    turns: list[dict] = []
    if hasattr(result, "itertuples"):  # pandas.DataFrame
        cols = list(result.columns)
        for row in result.itertuples(index=False):
            d = dict(zip(cols, row))
            speaker = d.get("speaker") or d.get("label") or "SPEAKER_??"
            turns.append(
                {"start": float(d["start"]), "end": float(d["end"]), "speaker": str(speaker)}
            )
        return turns
    if hasattr(result, "itertracks"):  # pyannote Annotation
        for turn, _track, speaker in result.itertracks(yield_label=True):
            turns.append({"start": float(turn.start), "end": float(turn.end), "speaker": str(speaker)})
        return turns
    if isinstance(result, (list, tuple)):
        return [t for t in result if isinstance(t, dict)]
    return turns


def assign_speakers(words: list[dict], turns: list[dict]) -> list[dict]:
    """Приписать словам спикеров (по середине слова) и сгруппировать в строки."""
    for w in words:
        mid = (w["start"] + w["end"]) / 2
        sp = "SPEAKER_??"
        for t in turns:
            if t["start"] - 0.15 <= mid <= t["end"] + 0.15:
                sp = t["speaker"]
                break
        w["speaker"] = sp

    lines: list[dict] = []
    for w in words:
        if lines and lines[-1]["speaker"] == w["speaker"] and w["start"] - lines[-1]["end"] <= 1.5:
            lines[-1]["text"] += w["word"]
            lines[-1]["end"] = w["end"]
            lines[-1]["probs"].append(w["prob"])
        else:
            lines.append(
                {
                    "speaker": w["speaker"],
                    "start": w["start"],
                    "end": w["end"],
                    "text": w["word"],
                    "probs": [w["prob"]],
                }
            )
    return lines


def process_audio(audio_path: Path, session_dir: Path, args) -> None:
    glossary = load_glossary(include_wiki=False)  # короткий промпт для whisper (без вики-NPC)
    initial_prompt = build_initial_prompt(glossary)
    mapping = load_speaker_mapping(session_dir)

    print(f"[transcribe] {audio_path.name} → транскрипция…", file=sys.stderr)
    words = transcribe(audio_path, args.model, args.compute_type, initial_prompt)
    if not words:
        print(f"  предупреждение: пустой результат для {audio_path.name}", file=sys.stderr)
        return

    if args.no_diarize:
        turns = []
    else:
        token = args.hf_token or ""
        print(f"[transcribe] {audio_path.name} → диаризация…", file=sys.stderr)
        try:
            turns = diarize(audio_path, token, args.diarize_model, args.min_speakers, args.max_speakers)
        except Exception as e:  # noqa: BLE001 — диаризация не должна ронять весь пайплайн
            print(f"  диаризация не удалась ({e}) — продолжаю без разметки спикеров", file=sys.stderr)
            turns = []

    lines = assign_speakers(words, turns)

    raw_lines: list[str] = []
    review_lines: list[str] = []
    for ln in lines:
        speaker = render_speaker(ln["speaker"], mapping)
        ts = fmt_ts(ln["start"])
        avg = sum(ln["probs"]) / len(ln["probs"]) if ln["probs"] else 1.0
        raw_lines.append(f"[{ts}] {speaker}: {ln['text'].strip()}")
        if avg < args.low_conf:
            review_lines.append(
                f"{ts} - {fmt_ts(ln['end'])}  conf={avg:.2f}  [{speaker}]  {ln['text'].strip()}"
            )

    stem = audio_path.stem
    (session_dir / f"raw_{stem}.txt").write_text("\n".join(raw_lines) + "\n", encoding="utf-8")

    review_path = session_dir / f"review_{stem}.txt"
    if review_lines:
        header = f"Сегменты с низкой уверенностью (< {args.low_conf:.0%}) — переслушать:\n\n"
        review_path.write_text(header + "\n".join(review_lines) + "\n", encoding="utf-8")
    else:
        review_path.write_text("", encoding="utf-8")

    print(f"  → raw_{stem}.txt (+review_{stem}.txt)", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser(description="Транскрипция аудио сессии (faster-whisper + pyannote)")
    ap.add_argument("session_dir", type=Path, help="папка сессии с аудиофайлами")
    ap.add_argument("--model", default="large-v3", help="модель faster-whisper (large-v3 по умолчанию)")
    ap.add_argument("--compute-type", default="int8", choices=["int8", "float32"],
                    help="int8 быстрее, float32 точнее")
    ap.add_argument("--min-speakers", type=int, default=6)
    ap.add_argument("--max-speakers", type=int, default=8)
    ap.add_argument("--diarize-model", default="pyannote/speaker-diarization-3.1",
                    help="модель диаризации pyannote")
    ap.add_argument("--hf-token", default="", help="HuggingFace-токен (или HF_TOKEN в .env)")
    ap.add_argument("--low-conf", type=float, default=LOW_CONF_THRESHOLD,
                    help="порог низкой уверенности (0..1)")
    ap.add_argument("--no-diarize", action="store_true", help="отключить диаризацию")
    args = ap.parse_args()

    session_dir = args.session_dir.resolve()
    audio_files = discover_audio(session_dir)
    if not audio_files:
        print(f"В {session_dir} нет аудиофайлов (*.m4a/*.mp3/*.wav/…)")
        return 1

    print(f"Найдено аудио: {len(audio_files)} файл(ов)", file=sys.stderr)
    for af in audio_files:
        process_audio(af, session_dir, args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
