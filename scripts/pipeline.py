#!/usr/bin/env python3
"""Оркестратор: транскрипция → коррекция → суммаризация для папки сессии.

Использование:
  python scripts/pipeline.py 27_06_26
  python scripts/pipeline.py 27_06_26 --skip-transcribe   # только LLM-этапы
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from common import SCRIPTS_DIR


def run(script: str, session_dir: Path) -> int:
    cmd = [sys.executable, str(SCRIPTS_DIR / script), str(session_dir)]
    print(f"\n=== {script} ===", file=sys.stderr)
    return subprocess.call(cmd)


def main() -> int:
    ap = argparse.ArgumentParser(description="Полный пайплайн D&D-сессии")
    ap.add_argument("session_dir", type=Path, help="папка сессии с аудио")
    ap.add_argument("--skip-transcribe", action="store_true")
    ap.add_argument("--skip-correct", action="store_true")
    ap.add_argument("--skip-summarize", action="store_true")
    args = ap.parse_args()

    session_dir = args.session_dir.resolve()
    steps = []
    if not args.skip_transcribe:
        steps.append("transcribe.py")
    if not args.skip_correct:
        steps.append("correct.py")
    if not args.skip_summarize:
        steps.append("summarize.py")

    if not steps:
        print("Все шаги пропущены — нечего делать.", file=sys.stderr)
        return 0

    for s in steps:
        rc = run(s, session_dir)
        if rc != 0:
            print(f"Шаг {s} завершился с ошибкой (код {rc})", file=sys.stderr)
            return rc

    print("\nПайплайн завершён. Проверь summary.txt и validation_report.txt.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
