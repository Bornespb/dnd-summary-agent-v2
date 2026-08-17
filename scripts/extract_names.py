#!/usr/bin/env python3
"""extract_names.py — кандидаты в имена собственные из готовых транскриптов.

Сканирует .txt/.json транскрипты, находит слова с заглавной буквы, которых нет
в глоссарии (canonical name + aliases), и выводит отсортированные по частоте.
Пользователь вручную отбирает реальные имена в glossary.yaml.

Это bootstrap-шаг: помогает растить глоссарий после каждой сессии.

Использование:
  python scripts/extract_names.py /path/to/сессии \
      --glossary campaign/glossary.yaml --output candidates.txt
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

import yaml


def load_glossary_known(glossary_path: str) -> set[str]:
    """Из glossary.yaml (YAML) собирает множество известных слов (canonical + aliases)."""
    known: set[str] = set()
    p = Path(glossary_path)
    if not p.exists():
        return known
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    for category in data.values():
        if not isinstance(category, list):
            continue
        for entry in category:
            if isinstance(entry, dict):
                for key in ("name", "aliases"):
                    val = entry.get(key)
                    if isinstance(val, str):
                        known.add(val.lower())
                    elif isinstance(val, list):
                        known.update(v.lower() for v in val if isinstance(v, str))
            elif isinstance(entry, str):
                known.add(entry.lower())
    return known


def find_transcript_files(root_dir: str) -> list[Path]:
    root = Path(root_dir)
    files: list[Path] = []
    for ext in ["*.txt", "*.json"]:
        files.extend(root.rglob(ext))
    return sorted(files)


def extract_transcript_text(filepath: Path) -> str:
    try:
        content = filepath.read_text(encoding="utf-8")
    except Exception:
        return ""
    if filepath.suffix == ".json":
        try:
            data = json.loads(content)
            if isinstance(data, dict):
                if "text" in data:
                    return data["text"]
                if "segments" in data:
                    return " ".join(seg.get("text", "") for seg in data["segments"])
            return content
        except json.JSONDecodeError:
            return content
    return content


# Слова, которые пишутся с заглавной, но не являются именами (начало предложения и т.п.)
COMMON_CAPITALIZED_RU = {
    "я", "ты", "он", "она", "мы", "вы", "они",
    "мой", "твой", "его", "её", "наш", "ваш", "их",
    "меня", "тебя", "него", "неё", "нас", "вас",
    "мне", "тебе", "ему", "ей", "нам", "вам", "им",
    "да", "нет", "так", "вот", "ну", "же", "бы", "ли",
    "а", "и", "но", "или", "то", "что", "как", "где", "когда",
    "все", "всё", "это", "этот", "эта", "эти",
    "кто", "кого", "кому", "чем", "чём",
    "уже", "ещё", "очень", "тоже", "потом", "тут",
    "был", "была", "было", "были", "будет", "будут",
    "можно", "надо", "есть", "нету",
    "себя", "себе", "собой",
    "ничего", "никто", "нигде", "никогда",
    "один", "одна", "одно", "одни",
    "два", "три", "четыре", "пять",
    "если", "чтобы", "потому",
    "мастер", "ярость", "боже",
}

CAPITAL_WORD_RE = re.compile(r"\b[А-ЯЁA-Z][а-яёa-z]+\b")


def extract_candidates(text: str) -> Counter:
    candidates: Counter = Counter()
    for match in CAPITAL_WORD_RE.finditer(text):
        word = match.group()
        if word.lower() not in COMMON_CAPITALIZED_RU:
            candidates[word] += 1
    return candidates


def main() -> int:
    parser = argparse.ArgumentParser(description="Поиск кандидатов в имена собственные")
    parser.add_argument("root_dir", help="каталог с транскриптами сессий")
    parser.add_argument("--glossary", default="campaign/glossary.yaml",
                        help="путь к glossary.yaml")
    parser.add_argument("--min-count", type=int, default=2,
                        help="минимальное число вхождений кандидата (default: 2)")
    parser.add_argument("--output", help="сохранить в файл вместо stdout")
    args = parser.parse_args()

    if not Path(args.root_dir).is_dir():
        print(f"Error: каталог не найден: {args.root_dir}", file=sys.stderr)
        return 1

    existing = load_glossary_known(args.glossary)
    print(f"В глоссарии {len(existing)} известных слов", file=sys.stderr)

    files = find_transcript_files(args.root_dir)
    if not files:
        print(f"В {args.root_dir} нет .txt/.json файлов", file=sys.stderr)
        return 1
    print(f"Найдено {len(files)} транскриптов", file=sys.stderr)

    all_candidates: Counter = Counter()
    for fpath in files:
        text = extract_transcript_text(fpath)
        if text:
            all_candidates.update(extract_candidates(text))

    new = [
        (w, c) for w, c in all_candidates.most_common()
        if c >= args.min_count and w.lower() not in existing
    ]

    lines = [
        f"# Кандидаты (≥{args.min_count} вхождений, нет в глоссарии): {len(new)}",
        "# Отсортированы по частоте. Реальные имена добавь в glossary.yaml, шум отбрось.",
        "",
    ]
    header = ""
    for word, count in new:
        if count >= 10 and header != "frequent":
            header = "frequent"
            lines.append("# --- Частые (10+) ---")
        elif 5 <= count < 10 and header != "medium":
            header = "medium"
            lines.append("# --- Средние (5-9) ---")
        elif count < 5 and header != "rare":
            header = "rare"
            lines.append("# --- Редкие (2-4) ---")
        lines.append(f"{word}  # {count}×")

    output = "\n".join(lines)
    if args.output:
        Path(args.output).write_text(output, encoding="utf-8")
        print(f"Сохранено в {args.output}", file=sys.stderr)
    else:
        print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
