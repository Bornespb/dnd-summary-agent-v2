#!/usr/bin/env python3
"""Сформировать приоритизированный лист проверки фактов (Гейт 2).

Читает facts_*.json, глоссарий и review_*.txt, выдаёт facts_review.txt:
  1. Факты с [НЕИЗВЕСТНО] / неуверенными именами.
  2. Возможные противоречия (разные статусы/владельцы одного объекта).
  3. Кандидаты в новые имена (имена собственные не из глоссария).
  4. Цитаты фактов, пересекающиеся с низкоуверенными сегментами (review_*.txt).

После проверки поправь facts_*.json, затем: summarize.py <session> --summarize-only
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

from common import load_glossary, sorted_naturally

PROPER_RE = re.compile(r"[А-ЯЁ][а-яё]{2,}")
REVIEW_LINE_RE = re.compile(r"^[\d:]+\s+-\s+[\d:]+\s+conf=[\d.]+\s+\[\S+\]\s+(.*)$")
WORD_RE = re.compile(r"[а-яёa-z]+")

# имена собственные/существительные, которые не стоит предлагать как кандидатов
IGNORE_CANDIDATES = {
    "это", "тот", "так", "вот", "когда", "если", "пока", "очень", "совсем",
    "мастер", "игрок", "голос", "статуя", "дверь", "единорог", "призрак",
    "пьяный", "особняк", "лавка", "черепа",
}

# ключи, где живут имена собственные (для сбора кандидатов)
NAME_KEYS = {"actors", "decided_by", "name", "item", "enemy", "who", "acquired_by", "location"}

FACT_SECTIONS = (
    "scenes", "combat", "inscriptions", "items_acquired",
    "npcs_mentioned", "decisions_made", "status_changes", "dice_rolls",
)


def glossary_name_set(glossary: dict) -> set[str]:
    names: set[str] = set()
    for entries in glossary.values():
        if not isinstance(entries, list):
            continue
        for e in entries:
            if not isinstance(e, dict):
                continue
            for key in ("name", "aliases"):
                v = e.get(key)
                if isinstance(v, str):
                    names.add(v.lower())
                elif isinstance(v, list):
                    names.update(x.lower() for x in v if isinstance(x, str))
    return names


def iter_fact_strings(facts: dict):
    """Yield (section, entry, source) по всем записям с цитатой-источником."""
    for section in FACT_SECTIONS:
        for entry in facts.get(section) or []:
            if not isinstance(entry, dict):
                continue
            yield section, entry, entry.get("source", "")


def low_conf_words(session_dir: Path) -> set[str]:
    words: set[str] = set()
    for rf in sorted_naturally(session_dir.glob("review_*.txt")):
        for line in rf.read_text(encoding="utf-8").splitlines():
            m = REVIEW_LINE_RE.match(line)
            if not m:
                continue
            for w in WORD_RE.findall(m.group(1).lower()):
                if len(w) >= 4:
                    words.add(w)
    return words


def collect_candidates(node, known: set[str], out: Counter) -> None:
    """Рекурсивно собрать имена собственные из фактов, не входящие в глоссарий."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k in NAME_KEYS:
                vals = v if isinstance(v, list) else [v]
                for tok in vals:
                    if isinstance(tok, str):
                        for name in PROPER_RE.findall(tok):
                            key = name.lower()
                            if key in known or key in IGNORE_CANDIDATES:
                                continue
                            # фрагмент известного имени через дефис: «Гром» из «Гром-Ур»
                            if any(k.startswith(key + "-") for k in known):
                                continue
                            # падежная форма известного имени: «Минотавра» из «Минотавр»
                            if any(k.startswith(key) for k in known):
                                continue
                            if any(key.startswith(k) for k in known):
                                continue
                            out[name] += 1
            else:
                collect_candidates(v, known, out)
    elif isinstance(node, list):
        for item in node:
            collect_candidates(item, known, out)


def build_review(session_dir: Path, glossary: dict) -> str:
    known = glossary_name_set(glossary)
    fact_files = sorted_naturally(session_dir.glob("facts_*.json"))
    if not fact_files:
        return "Нет facts_*.json — сначала summarize.py <session> --extract-only\n"

    low_words = low_conf_words(session_dir)
    candidates: Counter = Counter()
    lines: list[str] = [
        "# Лист проверки фактов (Гейт 2)",
        "",
        "Проверь пункты в порядке важности, поправь facts_*.json, затем:",
        "  summarize.py <session> --summarize-only",
        "",
    ]

    anything = False

    for ff in fact_files:
        facts = json.loads(ff.read_text(encoding="utf-8"))
        unknown: list[str] = []
        contra: list[str] = []
        low: list[str] = []

        # 1. [НЕИЗВЕСТНО] / неуверенные имена
        for section, entry, _source in iter_fact_strings(facts):
            blob = json.dumps(entry, ensure_ascii=False)
            if "НЕИЗВЕСТНО" in blob or "НЕИЗВЕСТН" in blob:
                unknown.append(f"- {section}: {blob[:280]}")

        # 2. противоречия: разные статусы одного персонажа / разные владельцы предмета
        statuses: dict[str, set[str]] = {}
        for e in facts.get("status_changes") or []:
            who = (e.get("who") or "").strip().lower()
            st = (e.get("status") or "").strip().lower()
            if who and st:
                statuses.setdefault(who, set()).add(st)
        for who, sts in statuses.items():
            if len(sts) > 1:
                contra.append(f"- status_changes: '{who}' → {sorted(sts)}")

        owners: dict[str, set[str]] = {}
        for e in facts.get("items_acquired") or []:
            item = (e.get("item") or "").strip().lower()
            owner = (e.get("acquired_by") or "").strip().lower()
            if item and owner:
                owners.setdefault(item, set()).add(owner)
        for item, os in owners.items():
            if len(os) > 1:
                contra.append(f"- items_acquired: '{item}' владельцы {sorted(os)}")

        # 4. цитаты, пересекающиеся с низкоуверенными сегментами
        if low_words:
            for section, _entry, source in iter_fact_strings(facts):
                if not source:
                    continue
                src_words = {w for w in WORD_RE.findall(source.lower()) if len(w) >= 4}
                overlap = src_words & low_words
                if len(overlap) >= 3:
                    low.append(f"- {section}: {source[:200]}")

        # 3. кандидаты в глоссарий
        collect_candidates(facts, known, candidates)

        if unknown or contra or low:
            anything = True
            lines.append(f"## {ff.name}")
        if unknown:
            lines.append("### Неуверенные имена [НЕИЗВЕСТНО]")
            lines.extend(unknown)
        if contra:
            lines.append("### Возможные противоречия")
            lines.extend(contra)
        if low:
            lines.append("### Цитаты из низкоуверенных сегментов")
            lines.extend(low)

    lines.append("## Кандидаты в глоссарий (имена не из glossary.yaml)")
    if candidates:
        for name, cnt in candidates.most_common(40):
            lines.append(f"- {name}  (×{cnt})")
    else:
        lines.append("- (нет)")

    if not anything and not candidates:
        lines.append("")
        lines.append("Явных проблем не найдено — можно сразу summarize.py --summarize-only.")

    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="Лист проверки фактов (Гейт 2)")
    ap.add_argument("session_dir", type=Path)
    args = ap.parse_args()

    session_dir = args.session_dir.resolve()
    glossary = load_glossary()
    text = build_review(session_dir, glossary)
    out = session_dir / "facts_review.txt"
    out.write_text(text, encoding="utf-8")
    print(f"→ {out}", file=sys.stderr)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
