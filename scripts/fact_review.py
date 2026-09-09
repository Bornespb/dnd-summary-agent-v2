#!/usr/bin/env python3
"""Сформировать приоритизированный лист проверки фактов (Гейт 2).

Читает facts_*.json, глоссарий и review_*.txt, выдаёт facts_review.txt:
  1. Факты с [НЕИЗВЕСТНО] / неуверенными именами.
  2. Возможные противоречия (разные статусы/владельцы одного объекта).
  3. Кандидаты в новые имена (имена собственные не из глоссария).
  4. Цитаты фактов, пересекающиеся с низкоуверенными сегментами (review_*.txt).
  5. Подозрительные факты: имя/число в заявлении, не подтверждённое его source-цитатой.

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

# содержательные поля факта («заявление»), которые сверяем с source-цитатой.
# Поля-атрибуция (actors/name/… ) НЕ сверяем — это не заявления, а метки.
CLAIM_KEYS = ("description", "context", "decision", "summary")

# частые подлежащие/местоимения, которые капсируются в начале предложения и не являются именами
SUBJECT_WORDS = {
    "группа", "партия", "герои", "герой", "персонажи", "персонаж",
    "игроки", "игрок", "мастер", "он", "она", "они", "мы", "вы", "это", "сам", "сама",
}

NUM_RE = re.compile(r"\d+")

# имя собственное с внутренними дефисами («Гром-Ур», «Гром-Ура» как единое целое)
PROPER_RE2 = re.compile(r"[А-ЯЁ][а-яё]*(?:-[А-ЯЁ][а-яё]*)*")


def _word_in(text: str, word: str) -> bool:
    """Слово целиком (по границам букв/цифр), без учёта регистра."""
    return re.search(rf"(?<![а-яёa-z0-9]){re.escape(word)}(?![а-яёa-z0-9])", text) is not None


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
                vals = v if isinstance(v, list) else [v]
                for s in vals:
                    if not isinstance(s, str):
                        continue
                    names.add(s.lower())
                    # компоненты составных имён: «Фала Лефалир» → «фала», «лефалир»;
                    # «Гром-Ур» → «гром», «ур» — чтобы находить имя по первому слову/осколку
                    names.update(p.lower() for p in re.split(r"[\s-]+", s) if p)
    return names


def _known_stem(tok: str, known: set[str]) -> bool:
    """Совпадает ли токен с известным именем по 3-буквенной основе (падеж/краткая форма)."""
    return any(tok[:3] == k[:3] for k in known if len(k) >= 3)


def find_suspect_facts(facts: dict, glossary: dict) -> list[str]:
    """Имена/числа в заявлении факта, не подтверждённые его source-цитатой.

    Детерминированная факт-проверка: у каждой записи есть source (дословная
    выдержка из транскрипта) и содержательное поле (description/context/decision).
    Если в содержательном поле есть имя собственное или число, которого нет ни в
    source, ни в глоссарии, — это кандидат в галлюцинацию экстракции.
    """
    known = glossary_name_set(glossary)
    out: list[str] = []
    for section, entry, source in iter_fact_strings(facts):
        if not source:
            continue
        src_low = source.lower()
        attr_tokens: set[str] = set()
        for k in ("actors", "decided_by", "acquired_by", "name", "enemy", "who", "item", "location"):
            v = entry.get(k)
            for tok in (v if isinstance(v, list) else [v]):
                if isinstance(tok, str):
                    attr_tokens.update(w.lower() for w in PROPER_RE.findall(tok))
        for ck in CLAIM_KEYS:
            text = entry.get(ck)
            if not isinstance(text, str):
                continue
            matches = list(PROPER_RE2.finditer(text))
            for i, m in enumerate(matches):
                key = m.group(0).lower()
                if i == 0 and not text[: m.start()].strip() and key not in known:
                    continue  # первое слово поля — обычно глагол/подлежащее, не имя
                if key in known or key in attr_tokens or key in SUBJECT_WORDS:
                    continue
                if _known_stem(key, known):
                    continue
                if _word_in(src_low, key):
                    continue
                out.append(f"- {section}.{ck}: имя «{m.group(0)}» в «{text.strip()[:70]}» — в source его нет")
            for num in NUM_RE.findall(text):
                if len(num) >= 2 and not _word_in(src_low, num):
                    out.append(f"- {section}.{ck}: число «{num}» в «{text.strip()[:70]}» — в source его нет")
    return out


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
        suspect: list[str] = []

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

        # 5. подозрительные факты: имя/число в заявлении, не подтверждённое source
        suspect = find_suspect_facts(facts, glossary)

        # 3. кандидаты в глоссарий
        collect_candidates(facts, known, candidates)

        if unknown or contra or low or suspect:
            anything = True
            lines.append(f"## {ff.name}")
        if unknown:
            lines.append("### Неуверенные имена [НЕИЗВЕСТНО]")
            lines.extend(unknown)
        if contra:
            lines.append("### Возможные противоречия")
            lines.extend(contra)
        if suspect:
            lines.append("### Подозрительные факты (имя/число не подтверждено source-цитатой)")
            lines.extend(suspect)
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
