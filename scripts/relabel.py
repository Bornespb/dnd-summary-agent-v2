#!/usr/bin/env python3
"""Переписать SPEAKER_XX → имена в raw_*.txt по speakers.yaml БЕЗ повторной транскрипции.

Гейт 1 (спикеры): заполни speakers.yaml (SPEAKER_XX: имя), затем:
  python scripts/relabel.py 27_06_26

Идемпотентно и неразрушающе:
  - исходная версия с SPEAKER_XX сохраняется в raw_<имя>.txt.orig;
  - заменяются ТОЛЬКО токены SPEAKER_XX; уже проставленные имена не трогаются;
  - повторный запуск с исправленным speakers.yaml пере-мапит заново (из .orig).
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from common import load_speaker_mapping, sorted_naturally

LINE_RE = re.compile(r"^(\[[0-9:]+\])\s+(\S+):\s*(.*)$")


def relabel_file(path: Path, mapping: dict) -> int:
    orig = path.with_suffix(path.suffix + ".orig")
    if not orig.exists():
        orig.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")

    out: list[str] = []
    changed = 0
    for line in orig.read_text(encoding="utf-8").splitlines():
        m = LINE_RE.match(line)
        if m and m.group(2).startswith("SPEAKER"):
            ts, speaker, text = m.group(1), m.group(2), m.group(3)
            name = mapping.get(speaker, speaker)  # неизвестные остаются SPEAKER_XX
            out.append(f"{ts} {name}: {text}")
            if name != speaker:
                changed += 1
        else:
            out.append(line)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return changed


def main() -> int:
    ap = argparse.ArgumentParser(description="Переименовать SPEAKER_XX в raw_*.txt по speakers.yaml")
    ap.add_argument("session_dir", type=Path)
    args = ap.parse_args()

    session_dir = args.session_dir.resolve()
    mapping = load_speaker_mapping(session_dir)
    if mapping is None:
        print(f"В {session_dir} нет speakers.yaml — нечего применять. "
              f"Создай файл вида 'SPEAKER_03: Тиаго'.", file=sys.stderr)
        return 0

    raw_files = sorted_naturally(session_dir.glob("raw_*.txt"))
    if not raw_files:
        print(f"В {session_dir} нет raw_*.txt", file=sys.stderr)
        return 1

    print(f"Маппинг спикеров: {mapping}", file=sys.stderr)
    total = 0
    for rf in raw_files:
        n = relabel_file(rf, mapping)
        total += n
        print(f"[relabel] {rf.name}: заменено строк {n}", file=sys.stderr)
    print(f"Готово: заменено строк {total}. Дальше: python scripts/correct.py {session_dir}",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
