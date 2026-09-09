#!/usr/bin/env python3
"""Скрейпер вики кампании «Драконий Куш» → campaign/wiki_glossary.yaml.

Новый источник: https://dnd-wdh.eliriand.ru (Obsidian Digital Garden).
Индекс страниц берётся из /sitemap.xml, и из него тянутся ВСЕ страницы вики,
раскладываясь по секциям глоссария по префиксу пути (см. SECTION_RULES).

Секции и их источники:
  npcs          /mir/personazhi/*           персонажи и группы («Досье» дополняет заметку)
  deities       /mir/personazhi/bozhestva/* божества
  locations     /mir/lokaczii/*             локации и районы
  items         /mir/predmety/*             предметы
  organizations /mir/organizaczii/*         организации
  party         /partiya/*                  персонажи игроков
  world         /mir/zhizn-v-voterdipe/*    справочник о быте Вотердипа
  mechanics     /mehaniki/*                 правила, глоссарий терминов, цены

Устойчивость к новым страницам: список страниц каждый раз читается из sitemap,
поэтому новые страницы в существующих категориях подхватываются автоматически.
Новые КАТЕГОРИИ (неизвестный префикс пути) не теряются — им назначается секция
по имени пути (auto_section). Явно пропускаются только нарратив/служебные
разделы: /zhurnal/*, /sessii/*, /404/ (SKIP_PREFIXES).

Страницы без извлекаемого текста (чистые таблицы/индексы) пропускаются. Англ.
имён в слагах больше нет (URL в русской транслитерации), поэтому aliases не
заполняются — только каноничное русское имя и заметка.

Вики — truth source кампании (ведёт DM). Ручной glossary.yaml при слиянии имеет
приоритет.

Использование:
  python scripts/scrape_wiki.py                 # → campaign/wiki_glossary.yaml
  python scripts/scrape_wiki.py --base https://dnd-wdh.eliriand.ru
"""
from __future__ import annotations

import argparse
import html
import re
import sys
import time
from pathlib import Path

import requests
import yaml

DEFAULT_BASE = "https://dnd-wdh.eliriand.ru"
SITEMAP_PATH = "/sitemap.xml"
OUT = Path(__file__).resolve().parent.parent / "campaign" / "wiki_glossary.yaml"

# Порядок важен: более специфичные префиксы (bozhestva) раньше общего (personazhi).
SECTION_RULES: list[tuple[str, str]] = [
    ("/mir/personazhi/bozhestva/", "deities"),
    ("/mir/personazhi/", "npcs"),
    ("/mir/lokaczii/", "locations"),
    ("/mir/predmety/", "items"),
    ("/mir/organizaczii/", "organizations"),
    ("/partiya/", "party"),
    ("/mir/zhizn-v-voterdipe/", "world"),
    ("/mehaniki/", "mechanics"),
]
# Стабильный порядок секций в выходном YAML (остальные — по алфавиту после них).
SECTION_ORDER = [
    "npcs",
    "deities",
    "locations",
    "items",
    "organizations",
    "party",
    "world",
    "mechanics",
]
# Пути, которые сознательно не тянем (нарратив/служебные).
SKIP_PREFIXES = ("/zhurnal/", "/sessii/", "/404/")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (dnd-summary-pipeline; contact: repo owner)",
}
DELAY = 0.3  # пауза между запросами страниц — вежливость к серверу
MAX_NOTE = 1500  # лимит длины заметки в глоссарии


def strip_tags(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def fetch(url: str) -> str:
    """GET с повторами — в регионе с DPI SSL периодически рвётся.

    Сервер отдаёт `Content-Type: text/html` без charset, поэтому requests
    по умолчанию декодирует UTF-8 как ISO-8859-1. Ставим реальную кодировку.
    """
    last: Exception | None = None
    for attempt in range(3):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=30)
            resp.raise_for_status()
            resp.encoding = resp.apparent_encoding or "utf-8"
            return resp.text
        except requests.exceptions.RequestException as e:
            last = e
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
    assert last is not None
    raise last


def parse_sitemap(xml_text: str) -> list[str]:
    """Все пути (со слэшами) из sitemap.xml, в порядке появления."""
    return re.findall(r"<loc>(.*?)</loc>", xml_text)


def _main_html(html_text: str) -> str:
    """Контент <main> без скриптов/стилей (фолбэк — весь документ)."""
    m = re.search(r"<main[^>]*>(.*?)</main>", html_text, re.DOTALL)
    body = m.group(1) if m else html_text
    body = re.sub(r"<script.*?</script>", "", body, flags=re.DOTALL)
    body = re.sub(r"<style.*?</style>", "", body, flags=re.DOTALL)
    return body


def _strip_attribution(p: str) -> str:
    """Убирает хвостовую подпись источника («… — Справочник Воло по Вотердипу»)."""
    m = re.search(r"\s+[—–]\s+[^—–]+$", p)
    return p[: m.start()].strip() if m else p


def parse_page(html_text: str) -> dict | None:
    """Извлекает {title, desc, dossier} из страницы. None, если нет имени."""
    tm = re.search(r"<title>(.*?)</title>", html_text, re.DOTALL)
    if not tm:
        return None
    title = html.unescape(tm.group(1)).strip()
    if not title:
        return None

    body = _main_html(html_text)

    # Досье — абзац после заголовка «Досье»: <strong>Ключ:</strong> значение<br>…
    dossier: dict[str, str] = {}
    has_dossier = False
    dose_m = re.search(r"<h2[^>]*>\s*Досье\s*</h2>", body)
    if dose_m:
        has_dossier = True
        after = body[dose_m.end():]
        pm = re.search(r"<p>(.*?)</p>", after, re.DOTALL)
        if pm:
            for seg in re.split(r"<br\s*/?>", pm.group(1)):
                # после <br> часто идёт пробел — берём <strong> не с начала строки
                km = re.search(r"<strong>(.*?)</strong>\s*:?\s*(.*)", seg, re.DOTALL)
                if km:
                    key = strip_tags(km.group(1)).rstrip(":").strip()
                    val = strip_tags(km.group(2))
                    if key and val:
                        dossier[key] = val

    # Описание: у страниц с «Досье» — абзацы до него; у остальных — обычные абзацы.
    plain = re.sub(r"<blockquote.*?</blockquote>", "", body, flags=re.DOTALL)
    cut = plain.split('<h2', 1)[0] if has_dossier else plain
    paras = [strip_tags(p) for p in re.findall(r"<p>(.*?)</p>", cut, re.DOTALL)]
    # убираем пустые и строки-подписи источников («— Справочник Воло…»)
    paras = [p for p in paras if p and not p.startswith(("—", "–"))]
    desc = " ".join(paras).strip()

    # обычного текста нет — берём блок-цитаты (страницы-только-цитаты, напр. «Доблестный рыцарь»)
    if not desc:
        bq: list[str] = []
        for block in re.findall(r"<blockquote.*?</blockquote>", body, re.DOTALL):
            for p in re.findall(r"<p>(.*?)</p>", block, re.DOTALL):
                p = strip_tags(p)
                if not p or p.startswith(("—", "–")):
                    continue  # чистая подпись источника
                p = _strip_attribution(p)
                if p:
                    bq.append(p)
        desc = " ".join(bq).strip()

    return {"title": title, "desc": desc, "dossier": dossier}


def truncate(text: str, limit: int = MAX_NOTE) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text.rfind(" ", 0, limit)
    return (text[:cut] if cut > 0 else text[:limit]) + "…"


def build_note(desc: str, dossier: dict[str, str]) -> str:
    placeholders = {"?", "???", "—", "–", "-", "н/д"}
    parts = [
        p
        for p in (desc, dossier.get("Раса"), dossier.get("Род занятий"))
        if p and p.strip() not in placeholders
    ]
    return truncate(" · ".join(parts))


def auto_section(path: str) -> str:
    """Секция для неизвестной категории — из пути (напр. /mir/zaklinaniya/x/ → zaklinaniya)."""
    segs = [s for s in path.strip("/").split("/") if s]
    if segs and segs[0] == "mir" and len(segs) > 1:
        return segs[1]
    return segs[0] if segs else "other"


def classify(paths: list[str]) -> tuple[dict[str, list[str]], list[str]]:
    """Разносит пути по секциям. Новые категории получают секцию автоматически
    (auto_section); исключаются только SKIP_PREFIXES. Возвращает (sections, skipped)."""
    sections: dict[str, list[str]] = {s: [] for s in SECTION_ORDER}
    skipped: list[str] = []
    for p in paths:
        if p.startswith(SKIP_PREFIXES):
            skipped.append(p)
            continue
        matched = False
        for prefix, section in SECTION_RULES:
            if p.startswith(prefix):
                sections.setdefault(section, []).append(p)
                matched = True
                break
        if not matched:
            sections.setdefault(auto_section(p), []).append(p)
    for s in sections:
        sections[s] = sorted(set(sections[s]))
    return sections, sorted(set(skipped))


def main() -> int:
    ap = argparse.ArgumentParser(description="Скрейпер вики → campaign/wiki_glossary.yaml")
    ap.add_argument("--base", default=DEFAULT_BASE, help="базовый URL вики (без /ru)")
    ap.add_argument("--sitemap", default=SITEMAP_PATH, help="путь к sitemap (по умолч. /sitemap.xml)")
    ap.add_argument("--delay", type=float, default=DELAY, help="пауза между запросами, с")
    ap.add_argument("-o", "--output", default=str(OUT), help="путь к выходному YAML")
    args = ap.parse_args()

    base = args.base.rstrip("/")
    try:
        sitemap = fetch(base + args.sitemap)
    except requests.exceptions.RequestException as e:
        print(f"Не удалось получить sitemap: {e}", file=sys.stderr)
        return 1

    sections, skipped_prefixes = classify(parse_sitemap(sitemap))
    # порядок: фиксированные секции, затем авто-секции по алфавиту
    section_order = list(SECTION_ORDER) + sorted(set(sections) - set(SECTION_ORDER))
    total = sum(len(v) for v in sections.values())
    if total == 0:
        print("В sitemap не найдено ни одной страницы — проверь --base", file=sys.stderr)
        return 1

    entries: dict[str, list[dict]] = {s: [] for s in section_order}
    failed: list[str] = []   # ошибки запроса/парсинга
    skipped: list[str] = []  # страницы без извлекаемого текста (таблицы/индексы)
    done = 0

    def scrape(path: str) -> dict | None:
        nonlocal done
        done += 1
        try:
            return parse_page(fetch(base + path))
        except requests.exceptions.RequestException as e:
            print(f"  [{done}/{total}] {path}: ОШИБКА {e}", file=sys.stderr)
            failed.append(path)
            return None

    for section in section_order:
        for path in sections[section]:
            page = scrape(path)
            if page is None:
                time.sleep(args.delay)
                continue
            note = build_note(page["desc"], page["dossier"]) if section == "npcs" else truncate(page["desc"])
            if not note:
                skipped.append(path)
                print(f"  [{done}/{total}] {section}: пропуск (нет текста): {page['title']}", file=sys.stderr)
                time.sleep(args.delay)
                continue
            entries[section].append({"name": page["title"], "aliases": [], "note": note})
            print(f"  [{done}/{total}] {section}: {page['title']}", file=sys.stderr)
            time.sleep(args.delay)

    result: dict = {}
    for section in section_order:
        entries[section].sort(key=lambda x: x["name"].lower())
        if entries[section]:
            result[section] = entries[section]

    meta: dict = {}
    if failed:
        meta["failed_slugs"] = failed
    if skipped:
        meta["skipped_slugs"] = skipped
    if skipped_prefixes:
        meta["skipped_prefixes"] = skipped_prefixes
    if meta:
        result["_meta"] = meta

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "# Авто-импорт из вики кампании «Драконий Куш» (truth source).\n"
        f"# Источник: {base}{args.sitemap}\n"
        "# НЕ редактировать вручную — перегенерировать: python scripts/scrape_wiki.py\n"
        "# Ручные правки вноси в campaign/glossary.yaml (при слиянии он приоритетнее).\n"
    )
    out.write_text(
        header + yaml.safe_dump(result, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    counts = ", ".join(f"{s}={len(entries[s])}" for s in section_order if entries[s])
    print(f"\nГотово: {counts} → {out}", file=sys.stderr)
    if skipped:
        print(f"Пропущено без текста ({len(skipped)}): {', '.join(skipped)}", file=sys.stderr)
    if skipped_prefixes:
        print(f"Пропущено по префиксу ({len(skipped_prefixes)}): {', '.join(skipped_prefixes)}", file=sys.stderr)
    if failed:
        print(f"Ошибки ({len(failed)}): {', '.join(failed)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
