#!/usr/bin/env python3
"""Скрейпер вики кампании «Драконий Куш» → campaign/wiki_glossary.yaml.

Тянет список NPC с https://dragonheist.eliriand.ru/ru/npcs, затем каждую
страницу NPC, извлекает {русское имя, англ. slug, описание, досье}.
На выходе — campaign/wiki_glossary.yaml с разделами npcs и locations
(локации берутся из поля «Локация» в досье каждого NPC).

Вики — truth source кампании (ведёт DM), поэтому файл считается авторитетным
для каноничных написаний. Ручной glossary.yaml при слиянии имеет приоритет.

Использование:
  python scripts/scrape_wiki.py                 # → campaign/wiki_glossary.yaml
  python scripts/scrape_wiki.py --base https://dragonheist.eliriand.ru/ru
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

DEFAULT_BASE = "https://dragonheist.eliriand.ru/ru"
INDEX_PATH = "/npcs"
OUT = Path(__file__).resolve().parent.parent / "campaign" / "wiki_glossary.yaml"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (dnd-summary-pipeline; contact: repo owner)",
}
DELAY = 0.3  # пауза между запросами страниц — вежливость к серверу

# Служебные слова, которые не капитализируем внутри англ. имён.
_SMALL = {"the", "of", "and", "de", "von", "van", "du"}


def strip_tags(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def slug_to_en(slug: str) -> str:
    """laeral-silverhand → Laeral Silverhand; rishaal-the-page-turner → Rishaal the Page Turner."""
    words = slug.split("-")
    out = []
    for i, w in enumerate(words):
        if not w:
            continue
        out.append(w if (w in _SMALL and i != 0) else w.capitalize())
    return " ".join(out)


def fetch(url: str) -> str:
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.text


def parse_index(html_text: str) -> list[tuple[str, str]]:
    """Список (slug, русское имя) из индекса NPC. Красные ссылки пропускаем."""
    links: list[tuple[str, str]] = []
    for m in re.finditer(r'<a href="(/npcs/[a-z0-9-]+)"([^>]*)>(.*?)</a>', html_text, re.DOTALL):
        href, attrs, text = m.group(1), m.group(2), strip_tags(m.group(3))
        if "is-invalid-page" in attrs:
            continue  # страница ещё не создана
        links.append((href.rsplit("/", 1)[-1], text))
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for slug, text in links:
        if slug not in seen:
            seen.add(slug)
            out.append((slug, text))
    return out


def parse_npc_page(html_text: str, slug: str) -> dict | None:
    """Извлекает имя, описание и досье со страницы NPC. None, если страница пуста."""
    m = re.search(r'<page[^>]*\btitle="([^"]*)"', html_text)
    if not m:
        return None
    title = html.unescape(m.group(1)).strip()
    if not title:
        return None

    # Описание — абзацы <p> до блока «Досье» (div.dossier-wrapper).
    cut = html_text.split('<div class="dossier-wrapper"', 1)[0]
    paras = [strip_tags(p) for p in re.findall(r"<p>(.*?)</p>", cut, re.DOTALL)]
    desc = " ".join(p for p in paras if p).strip()

    # Досье — таблица «ключ → значение» (теги идут с переносами строк).
    dossier: dict[str, str] = {}
    for tr in re.finditer(r"<tr>(.*?)</tr>", html_text, re.DOTALL):
        cells = re.findall(r"<td>(.*?)</td>", tr.group(1), re.DOTALL)
        if len(cells) == 2:
            dossier[strip_tags(cells[0])] = strip_tags(cells[1])

    return {"name": title, "slug": slug, "desc": desc, "dossier": dossier}


def build_note(desc: str, dossier: dict[str, str]) -> str:
    parts = [p for p in (desc, dossier.get("Раса"), dossier.get("Род занятий")) if p]
    note = " · ".join(parts)
    note = re.sub(r"\s+", " ", note).strip()
    if len(note) > 220:
        cut = note.rfind(" ", 0, 220)
        note = (note[:cut] if cut > 0 else note[:220]) + "…"
    return note


def main() -> int:
    ap = argparse.ArgumentParser(description="Скрейпер вики → campaign/wiki_glossary.yaml")
    ap.add_argument("--base", default=DEFAULT_BASE, help="базовый URL вики (с /ru)")
    ap.add_argument("--delay", type=float, default=DELAY, help="пауза между запросами, с")
    ap.add_argument("-o", "--output", default=str(OUT), help="путь к выходному YAML")
    args = ap.parse_args()

    base = args.base.rstrip("/")
    index_html = fetch(base + INDEX_PATH)
    npc_links = parse_index(index_html)
    if not npc_links:
        print("Не найдено ни одной ссылки на NPC — проверь URL", file=sys.stderr)
        return 1

    npcs: list[dict] = []
    locations: set[str] = set()
    failed: list[str] = []

    for i, (slug, index_name) in enumerate(npc_links, 1):
        url = f"{base}/npcs/{slug}"
        try:
            page = parse_npc_page(fetch(url), slug)
        except requests.exceptions.RequestException as e:
            print(f"  [{i}/{len(npc_links)}] {slug}: ОШИБКА {e}", file=sys.stderr)
            failed.append(slug)
            continue

        if page is None:
            print(f"  [{i}/{len(npc_links)}] {slug}: пусто, пропускаю", file=sys.stderr)
            failed.append(slug)
            continue

        name = page["name"]
        en = slug_to_en(slug)
        note = build_note(page["desc"], page["dossier"])
        npcs.append({"name": name, "aliases": [en], "note": note})
        loc = page["dossier"].get("Локация")
        if loc:
            loc = re.sub(r"\s+", " ", loc).strip().strip('"“”«»')
            if loc and loc != "???" and not loc.endswith("?"):
                locations.add(loc)
        print(f"  [{i}/{len(npc_links)}] {name} ({en})", file=sys.stderr)
        time.sleep(args.delay)

    npcs.sort(key=lambda x: x["name"].lower())
    loc_list = [{"name": n, "aliases": []} for n in sorted(locations, key=str.lower)]

    result = {
        "npcs": npcs,
        "locations": loc_list,
    }
    if failed:
        result["_meta"] = {"failed_slugs": failed}

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "# Авто-импорт из вики кампании «Драконий Куш» (truth source).\n"
        f"# Источник: {base}/npcs\n"
        "# НЕ редактировать вручную — перегенерировать: python scripts/scrape_wiki.py\n"
        "# Ручные правки вноси в campaign/glossary.yaml (при слиянии он приоритетнее).\n"
    )
    out.write_text(
        header + yaml.safe_dump(result, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    print(f"\nГотово: {len(npcs)} NPC, {len(loc_list)} локаций → {out}", file=sys.stderr)
    if failed:
        print(f"Пропущено ({len(failed)}): {', '.join(failed)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
