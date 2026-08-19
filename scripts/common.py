"""Общие утилиты пайплайна D&D-суммаризации «Драконий Куш».

Содержит: загрузку .env, глоссария, промптов; клиент DeepSeek;
сборку initial_prompt для Whisper; вспомогательные функции.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
CAMPAIGN_DIR = REPO_ROOT / "campaign"
PROMPTS_DIR = REPO_ROOT / "prompts"
SCRIPTS_DIR = REPO_ROOT / "scripts"
GLOSSARY_PATH = CAMPAIGN_DIR / "glossary.yaml"
WIKI_GLOSSARY_PATH = CAMPAIGN_DIR / "wiki_glossary.yaml"

AUDIO_EXTS = {".m4a", ".mp3", ".wav", ".mp4", ".flac", ".ogg", ".aac", ".m4b", ".opus"}


def load_dotenv(path: Path | None = None) -> None:
    """Минимальный загрузчик .env (без внешних зависимостей)."""
    p = path or (REPO_ROOT / ".env")
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def load_glossary(path: Path | None = None, include_wiki: bool = True) -> dict:
    """Глоссарий: ручной glossary.yaml + вики-импорт (wiki_glossary.yaml).

    Вики — truth source кампании (генерируется scripts/scrape_wiki.py).
    Ручной glossary.yaml при совпадении имени приоритетнее, aliases из обоих
    источников объединяются. include_wiki=False — только ручной (для короткого
    initial_prompt у Whisper).
    """
    with open(path or GLOSSARY_PATH, encoding="utf-8") as f:
        glossary = yaml.safe_load(f) or {}
    if include_wiki and path is None and WIKI_GLOSSARY_PATH.exists():
        with open(WIKI_GLOSSARY_PATH, encoding="utf-8") as f:
            wiki = yaml.safe_load(f) or {}
        glossary = merge_glossary(glossary, wiki)
    return glossary


def merge_glossary(manual: dict, wiki: dict) -> dict:
    """Слить вики-глоссарий с ручным: ручной приоритетнее, aliases объединяются."""
    sections = list(dict.fromkeys([*manual.keys(), *[k for k in wiki.keys() if k != "_meta"]]))
    merged: dict = {}
    for section in sections:
        manual_entries = manual.get(section) if isinstance(manual.get(section), list) else []
        wiki_entries = wiki.get(section) if isinstance(wiki.get(section), list) else []
        by_name: dict[str, dict] = {}
        order: list[str] = []
        for entry in [*wiki_entries, *manual_entries]:  # ручной поверх вики
            if not (isinstance(entry, dict) and entry.get("name")):
                continue
            name = entry["name"]
            if name in by_name:
                cur = by_name[name]
                aliases: list = []
                for a in [*(entry.get("aliases") or []), *(cur.get("aliases") or [])]:
                    if a not in aliases:
                        aliases.append(a)
                cur["aliases"] = aliases
                if entry.get("note"):
                    cur["note"] = entry["note"]
                for k, v in entry.items():
                    if k not in ("name", "aliases", "note") and k not in cur:
                        cur[k] = v
            else:
                by_name[name] = dict(entry)
                order.append(name)
        merged[section] = [by_name[n] for n in order]
    return merged


def glossary_to_text(glossary: dict) -> str:
    """Глоссарий → YAML-текст для подстановки в {{GLOSSARY_YAML}}."""
    return yaml.safe_dump(glossary, allow_unicode=True, sort_keys=False)


def render_prompt(template_name: str, **kwargs) -> str:
    """Загрузить промпт из prompts/ и подставить плейсхолдеры {{KEY}}."""
    text = (PROMPTS_DIR / template_name).read_text(encoding="utf-8")
    for key, value in kwargs.items():
        text = text.replace("{{" + key + "}}", str(value))
    return text


def deepseek_chat(
    prompt: str,
    *,
    temperature: float = 0.2,
    max_tokens: int = 8192,
    json_mode: bool = False,
    max_retries: int = 5,
) -> str:
    """Один вызов DeepSeek (OpenAI-совместимый API) с повторами при сетевых сбоях.

    В регионе с DPI SSL-соединение к API периодически рвётся (SSLEOFError),
    поэтому повторяем с экспоненциальной задержкой на сетевые сбои и 5xx.
    4xx (авторизация и т.п.) не повторяем.
    """
    import requests  # ленивый импорт: build_prompt/transcribe работают без сети
    import time

    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "DEEPSEEK_API_KEY не задан — добавь его в .env (см. .env.example) "
            "или экспортируй переменную окружения."
        )
    url = f"{os.environ.get('DEEPSEEK_BASE_URL', 'https://api.deepseek.com')}/chat/completions"
    payload = {
        "model": os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    last_err: Exception | None = None
    for attempt in range(max_retries):
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=600)
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"]
        except requests.exceptions.HTTPError as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status is not None and status >= 500:
                last_err = e  # 5xx — ретраим
            else:
                raise  # 4xx — не ретраим
        except (
            requests.exceptions.SSLError,
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
        ) as e:
            last_err = e  # сетевые сбои — ретраим

        if attempt < max_retries - 1:
            wait = 2 ** attempt  # 1, 2, 4, 8, 16 с
            print(
                f"  [deepseek] сбой ({type(last_err).__name__}), повтор через {wait}с…",
                file=sys.stderr,
            )
            time.sleep(wait)

    raise last_err if last_err is not None else RuntimeError("deepseek_chat: исчерпаны повторы")


def parse_json_lenient(text: str):
    """Терпимый разбор JSON из ответа LLM (срезает markdown-обёртку)."""
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL)
    if m:
        text = m.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"Не удалось разобрать JSON из ответа LLM: {e}") from e


def build_initial_prompt(glossary: dict) -> str:
    """Собрать связный initial_prompt для Whisper из glossary.yaml (≤ ~200 токенов)."""
    parts = ["Это запись настольной ролевой игры D&D на русском языке."]
    characters = glossary.get("characters") or []
    if characters:
        desc = ", ".join(f"{c.get('class', '')} {c['name']}".strip() for c in characters)
        parts.append(f"Игроки: {desc}.")
    locations = glossary.get("locations") or []
    if locations:
        names = ", ".join(f"«{l['name']}»" for l in locations)
        parts.append(f"Локации: {names}.")
    npcs = glossary.get("npcs") or []
    if npcs:
        parts.append("NPC: " + ", ".join(n["name"] for n in npcs) + ".")
    items = glossary.get("items") or []
    if items:
        parts.append("Предметы: " + ", ".join(i["name"] for i in items) + ".")
    spells = glossary.get("spells") or []
    if spells:
        parts.append("В бою звучат заклинания: " + ", ".join(s["name"] for s in spells) + ".")
    return " ".join(parts)


def chunk_text(text: str, max_chars: int = 12000) -> list[str]:
    """Разбить текст на чанки по границам строк (для длинных транскриптов)."""
    lines = text.split("\n")
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for line in lines:
        if cur and cur_len + len(line) + 1 > max_chars:
            chunks.append("\n".join(cur))
            cur, cur_len = [], 0
        cur.append(line)
        cur_len += len(line) + 1
    if cur:
        chunks.append("\n".join(cur))
    return chunks


def natural_key(path) -> tuple:
    """Ключ natural-sort по числовой последовательности в имени файла.

    Надёжнее mtime: при копировании/экспорте mtime и creation_time меняются и не
    отражают порядок записи (см. 23_05_26, где mtime «48» раньше «47», хотя по
    содержанию «47» — первая часть). Числа в имени — стабильный сигнал:
      «Новая запись 47» < «Новая запись 48»
      «Dh27_06» < «Dh27_06-2» < «Dh_27_06-3»
      «Dh_13_06» < «Dh13_06_2»
    """
    nums = tuple(int(n) for n in re.findall(r"\d+", Path(path).stem))
    return (nums, Path(path).stem)


def sorted_naturally(paths) -> list[Path]:
    return sorted(paths, key=natural_key)


def discover_audio(session_dir: Path) -> list[Path]:
    """Все аудиофайлы в папке сессии (без скрытых), в порядке частей (natural-sort)."""
    files = [
        p
        for p in session_dir.iterdir()
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS and not p.name.startswith(".")
    ]
    return sorted_naturally(files)


def load_speaker_mapping(session_dir: Path) -> dict | None:
    """Читает speakers.yaml из папки сессии: {SPEAKER_XX: имя}."""
    path = session_dir / "speakers.yaml"
    if not path.exists():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    mapping = {k: v for k, v in data.items() if isinstance(v, str)}
    return mapping or None


def render_speaker(speaker: str, mapping: dict | None) -> str:
    """Применить маппинг спикеров; неопознанные → «Игрок» (если маппинг задан)."""
    if mapping is None:
        return speaker
    return mapping.get(speaker, "Игрок")


def fmt_ts(seconds: float) -> str:
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


load_dotenv()
