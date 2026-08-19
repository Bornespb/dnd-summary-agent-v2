#!/usr/bin/env python3
"""LLM-коррекция транскрипта по глоссарию (DeepSeek).

Для каждого raw_*.txt в папке сессии создаёт corrected_<имя>.txt.
Длинные транскрипты автоматически бьются на чанки (DeepSeek отдаёт ≤8K токенов).

Использование:
  python scripts/correct.py 27_06_26
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from common import chunk_text, deepseek_chat, glossary_to_text, load_glossary, render_prompt, sorted_naturally


def correct_text(text: str, glossary: dict) -> str:
    chunks = chunk_text(text)
    if len(chunks) == 1:
        prompt = render_prompt(
            "correct-transcript.md", GLOSSARY_YAML=glossary_to_text(glossary), TRANSCRIPT=text
        )
        return deepseek_chat(prompt, temperature=0.0).strip()

    corrected: list[str] = []
    for i, ch in enumerate(chunks, 1):
        print(f"  чанк {i}/{len(chunks)} ({len(ch)} симв.)…", file=sys.stderr)
        prompt = render_prompt(
            "correct-transcript.md", GLOSSARY_YAML=glossary_to_text(glossary), TRANSCRIPT=ch
        )
        corrected.append(deepseek_chat(prompt, temperature=0.0).strip())
    return "\n\n".join(corrected)


def main() -> int:
    ap = argparse.ArgumentParser(description="LLM-коррекция транскрипта по глоссарию")
    ap.add_argument("session_dir", type=Path)
    args = ap.parse_args()

    session_dir = args.session_dir.resolve()
    raw_files = sorted_naturally(session_dir.glob("raw_*.txt"))
    if not raw_files:
        print(f"В {session_dir} нет raw_*.txt — сначала запусти transcribe.py", file=sys.stderr)
        return 1

    glossary = load_glossary()
    for rf in raw_files:
        out_name = rf.name.replace("raw_", "corrected_", 1)
        out_path = session_dir / out_name
        if out_path.exists():
            print(f"[correct] {out_name} уже есть — пропускаю", file=sys.stderr)
            continue
        print(f"[correct] {rf.name} → {out_name}", file=sys.stderr)
        text = rf.read_text(encoding="utf-8")
        out_path.write_text(correct_text(text, glossary) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
