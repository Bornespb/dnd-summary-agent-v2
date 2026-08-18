#!/usr/bin/env python3
"""Генерация initial_prompt.txt для Whisper из glossary.yaml.

Использование:
  python scripts/build_prompt.py                 # → campaign/initial_prompt.txt
  python scripts/build_prompt.py -o /tmp/p.txt
"""
from __future__ import annotations

import argparse
from pathlib import Path

from common import build_initial_prompt, load_glossary


def main() -> int:
    ap = argparse.ArgumentParser(description="Собрать initial_prompt из глоссария")
    ap.add_argument("-o", "--output", default="campaign/initial_prompt.txt")
    args = ap.parse_args()

    prompt = build_initial_prompt(load_glossary(include_wiki=False))
    out = Path(args.output)
    out.write_text(prompt + "\n", encoding="utf-8")
    print(f"initial_prompt ({len(prompt)} симв.) → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
