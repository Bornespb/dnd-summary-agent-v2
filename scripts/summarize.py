#!/usr/bin/env python3
"""Полный цикл суммаризации сессии (DeepSeek).

Цепочка на папке сессии (по каждой части corrected_*.txt):
  extract (факты с источниками) + summarize-part (конспект части)
  → merge (склейка частей) → validate (проверка имён и галлюцинаций)

Выход:
  facts_<имя>.json      — извлечённые факты с источниками и таймкодами [HH:MM:SS]
  summary_part_N.md     — конспект каждой части
  summary.txt           — финальный склеенный конспект
  validation_report.txt — отчёт валидации (ошибки имён / галлюцинации / пропуски)

Использование:
  python scripts/summarize.py 27_06_26
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

from common import (
    chunk_text,
    deepseek_chat,
    glossary_to_text,
    load_glossary,
    parse_json_lenient,
    render_prompt,
    sorted_naturally,
)


def merge_facts(facts_list: list[dict]) -> dict:
    """Склеивает факты из частей: списки конкатенируются, скаляры — первое значение."""
    merged: dict = {}
    for facts in facts_list:
        if not isinstance(facts, dict):
            continue
        for key, val in facts.items():
            if isinstance(val, list):
                merged.setdefault(key, []).extend(val)
            elif key not in merged:
                merged[key] = val
    return merged


# --- Привязка таймкодов к цитатам-источникам ------------------------------

TS_PREFIX_RE = re.compile(r"^\[\d{2}:\d{2}:\d{2}\]\s*")
TS_LINE_RE = re.compile(r"^\[(\d{2}:\d{2}:\d{2})\]\s*(.*)$")
TS_WORD_RE = re.compile(r"[а-яёa-z0-9]+")
TS_QUOTE_KEYS = ("source", "quote")


def _ts_index(text: str) -> list[tuple[str, str]]:
    """Строки транскрипта: [(таймкод, тело строки 'Имя: текст')]."""
    index: list[tuple[str, str]] = []
    for line in text.splitlines():
        m = TS_LINE_RE.match(line.strip())
        if m:
            index.append((m.group(1), m.group(2).strip()))
    return index


def _ts_words(s: str) -> set[str]:
    """Значимые слова (>=3 букв/цифр) для сопоставления цитат."""
    return {w for w in TS_WORD_RE.findall(s.lower()) if len(w) >= 3}


def _find_quote_ts(quote: str, index: list[tuple[str, str]], window: int = 3) -> str | None:
    """Ищет строку(и) транскрипта, лучше всего покрывающие цитату, и возвращает таймкод.

    Окно до `window` подряд идущих строк — для цитат, переходящих через строки.
    """
    qwords = _ts_words(quote)
    if len(qwords) < 2:
        return None
    best_cov = 0.0
    best: tuple[int, int] | None = None  # (ширина окна, индекс строки)
    for i in range(len(index)):
        for w in range(1, window + 1):
            if i + w > len(index):
                break
            body = " ".join(t for _, t in index[i:i + w])
            line_words = _ts_words(body)
            if not line_words:
                continue
            matched = len(qwords & line_words)
            cov = matched / len(qwords)
            if matched < 2 or cov < 0.5:
                continue
            if cov > best_cov + 1e-9 or (abs(cov - best_cov) <= 1e-9 and best is not None and (w, i) < best):
                best_cov = cov
                best = (w, i)
    if best is None:
        return None
    return index[best[1]][0]


def _walk_entries(node) -> Iterator[dict]:
    """Рекурсивно обходит JSON фактов, отдавая каждый dict."""
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk_entries(v)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_entries(item)


def attach_timestamps(facts: dict, transcript: str, fallback: str | None = None) -> int:
    """Добавляет '[HH:MM:SS] ' к цитатам (source/quote) в фактах по таймкодам транскрипта.

    Таймкод берётся из самого транскрипта (детерминированно), а не со слов модели —
    это исключает выдуманные метки времени. Цитаты, которым не нашлось совпадения,
    остаются без изменений. `fallback` — запасной транскрипт (например raw_*.txt),
    если в основном нет строк с таймкодами.
    """
    index = _ts_index(transcript)
    fb_index = _ts_index(fallback) if fallback else []
    if not index and not fb_index:
        return 0
    attached = 0
    for entry in _walk_entries(facts):
        for key in TS_QUOTE_KEYS:
            quote = entry.get(key)
            if not isinstance(quote, str) or not quote or TS_PREFIX_RE.match(quote):
                continue
            ts = _find_quote_ts(quote, index)
            if ts is None and fb_index:
                ts = _find_quote_ts(quote, fb_index)
            if ts:
                entry[key] = f"[{ts}] {quote}"
                attached += 1
    return attached


def extract_facts(text: str, glossary: dict) -> dict:
    """Извлекает факты из транскрипта, разбивая длинный текст на чанки.

    DeepSeek (deepseek-chat) ограничивает вывод 8K токенов: на крупной части
    сессии extraction-JSON обрезается и не парсится (плотный бой с бросками
    даёт >8K токенов вывода на ~50K симв. входа). Бьём вход на ~25K симв.,
    извлекаем по чанкам и склеиваем через merge_facts.
    """
    facts_list: list[dict] = []
    for ch in chunk_text(text, max_chars=25000):
        prompt = render_prompt("extract.md", GLOSSARY_YAML=glossary_to_text(glossary), TRANSCRIPT=ch)
        parsed = None
        for attempt in range(3):
            # temperature=0 детерминирована — ретрай того же даст тот же битый JSON.
            # На повторах повышаем температуру, чтобы модель выдала другой (валидный) ответ.
            temp = (0.0, 0.3, 0.6)[attempt]
            raw = deepseek_chat(prompt, temperature=temp, json_mode=True)
            try:
                parsed = parse_json_lenient(raw)
                break
            except ValueError:
                print(f"  [extract] JSON не разобрался (попытка {attempt + 1}/3, temp={temp}), повтор…", file=sys.stderr)
                if attempt == 2:
                    print(f"  [extract] сырой ответ (первые 400 симв.): {raw[:400]!r}", file=sys.stderr)
        if parsed is None:
            raise ValueError("extract: не удалось получить валидный JSON после 3 попыток")
        facts_list.append(parsed)
    return merge_facts(facts_list)


def summarize_part(facts: dict, part_number: int, total_parts: int, glossary: dict) -> str:
    """Конспект части строго из извлечённых фактов (заземление против галлюцинаций)."""
    prompt = render_prompt(
        "summarize-part.md",
        GLOSSARY_YAML=glossary_to_text(glossary),
        FACTS_JSON=json.dumps(facts, ensure_ascii=False, indent=2),
        PART_NUMBER=part_number,
        TOTAL_PARTS=total_parts,
    )
    return deepseek_chat(prompt, temperature=0.2).strip()


def merge_parts(summaries: list[str]) -> str:
    parts_block = "\n\n".join(f"### Часть {i}\n{s}" for i, s in enumerate(summaries, 1))
    prompt = render_prompt("merge-parts.md", TOTAL_PARTS=len(summaries), PARTS=parts_block)
    return deepseek_chat(prompt, temperature=0.2).strip()


def validate(summary: str, facts: dict, glossary: dict) -> str:
    prompt = render_prompt(
        "validate.md",
        GLOSSARY_YAML=glossary_to_text(glossary),
        FACTS_JSON=json.dumps(facts, ensure_ascii=False, indent=2),
        SUMMARY_MD=summary,
    )
    return deepseek_chat(prompt, temperature=0.0).strip()


def main() -> int:
    ap = argparse.ArgumentParser(description="Суммаризация сессии (extract → summarize → merge → validate)")
    ap.add_argument("session_dir", type=Path)
    ap.add_argument("--extract-only", action="store_true",
                    help="только извлечь факты из corrected_*.txt → facts_*.json (гейт фактов)")
    ap.add_argument("--summarize-only", action="store_true",
                    help="суммаризовать из готовых facts_*.json (после проверки фактов человеком)")
    args = ap.parse_args()

    session_dir = args.session_dir.resolve()
    glossary = load_glossary()

    # --- Этап extract ---
    if not args.summarize_only:
        corrected_files = sorted_naturally(session_dir.glob("corrected_*.txt"))
        if not corrected_files:
            print(f"В {session_dir} нет corrected_*.txt — сначала запусти correct.py", file=sys.stderr)
            return 1
        facts_list: list[dict] = []
        for cf in corrected_files:
            text = cf.read_text(encoding="utf-8")
            print(f"[extract] {cf.name}…", file=sys.stderr)
            facts = extract_facts(text, glossary)
            raw_path = session_dir / cf.name.replace("corrected_", "raw_", 1)
            fallback = raw_path.read_text(encoding="utf-8") if raw_path.exists() else None
            attached = attach_timestamps(facts, text, fallback)
            print(f"  [extract] таймкоды привязаны к {attached} цитатам", file=sys.stderr)
            facts_list.append(facts)
            stem = cf.stem.replace("corrected_", "", 1)
            (session_dir / f"facts_{stem}.json").write_text(
                json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        if args.extract_only:
            print(f"Факты извлечены в facts_*.json. Проверь их через fact_review.py, "
                  f"затем: summarize.py {session_dir} --summarize-only", file=sys.stderr)
            return 0

    # --- Этап summarize (+ merge + validate) ---
    fact_files = sorted_naturally(session_dir.glob("facts_*.json"))
    if not fact_files:
        print(f"В {session_dir} нет facts_*.json — сначала запусти --extract-only", file=sys.stderr)
        return 1

    total = len(fact_files)
    facts_list = [json.loads(f.read_text(encoding="utf-8")) for f in fact_files]
    summaries: list[str] = []
    for i, facts in enumerate(facts_list, 1):
        print(f"[summarize] часть {i}/{total}…", file=sys.stderr)
        part = summarize_part(facts, i, total, glossary)
        summaries.append(part)
        (session_dir / f"summary_part_{i}.md").write_text(part + "\n", encoding="utf-8")

    print(f"[merge] {total} частей…", file=sys.stderr)
    merged = merge_parts(summaries)

    print("[validate] …", file=sys.stderr)
    merged_facts = merge_facts(facts_list)
    report = validate(merged, merged_facts, glossary)

    (session_dir / "summary.txt").write_text(merged + "\n", encoding="utf-8")
    (session_dir / "validation_report.txt").write_text(report + "\n", encoding="utf-8")

    print(f"Готово: {session_dir / 'summary.txt'} + {session_dir / 'validation_report.txt'}",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
