#!/usr/bin/env python3
"""Полный цикл суммаризации сессии (DeepSeek).

Цепочка на папке сессии (по каждой части corrected_*.txt):
  extract (факты с источниками) + summarize-part (конспект части)
  → merge (склейка частей) → validate (проверка имён и галлюцинаций)

Выход:
  facts_<имя>.json      — извлечённые факты с обязательными источниками
  summary_part_N.md     — конспект каждой части
  summary.txt           — финальный склеенный конспект
  validation_report.txt — отчёт валидации (ошибки имён / галлюцинации / пропуски)

Использование:
  python scripts/summarize.py 27_06_26
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from common import (
    deepseek_chat,
    glossary_to_text,
    load_glossary,
    parse_json_lenient,
    render_prompt,
    sorted_by_mtime,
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


def extract_facts(text: str, glossary: dict) -> dict:
    prompt = render_prompt("extract.md", GLOSSARY_YAML=glossary_to_text(glossary), TRANSCRIPT=text)
    raw = deepseek_chat(prompt, temperature=0.0, json_mode=True)
    return parse_json_lenient(raw)


def summarize_part(text: str, part_number: int, total_parts: int, glossary: dict) -> str:
    prompt = render_prompt(
        "summarize-part.md",
        GLOSSARY_YAML=glossary_to_text(glossary),
        TRANSCRIPT=text,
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
    args = ap.parse_args()

    session_dir = args.session_dir.resolve()
    corrected_files = sorted_by_mtime(session_dir.glob("corrected_*.txt"))
    if not corrected_files:
        print(f"В {session_dir} нет corrected_*.txt — сначала запусти correct.py", file=sys.stderr)
        return 1

    glossary = load_glossary()
    total = len(corrected_files)

    facts_list: list[dict] = []
    summaries: list[str] = []
    for i, cf in enumerate(corrected_files, 1):
        text = cf.read_text(encoding="utf-8")

        print(f"[extract] {cf.name}…", file=sys.stderr)
        facts = extract_facts(text, glossary)
        facts_list.append(facts)
        stem = cf.stem.replace("corrected_", "", 1)
        (session_dir / f"facts_{stem}.json").write_text(
            json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        print(f"[summarize] {cf.name} (часть {i}/{total})…", file=sys.stderr)
        part = summarize_part(text, i, total, glossary)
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
