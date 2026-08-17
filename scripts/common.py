"""Общие утилиты пайплайна D&D-суммаризации «Драконий Куш».

Содержит: загрузку .env, глоссария, промптов; клиент DeepSeek;
сборку initial_prompt для Whisper; вспомогательные функции.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
CAMPAIGN_DIR = REPO_ROOT / "campaign"
PROMPTS_DIR = REPO_ROOT / "prompts"
SCRIPTS_DIR = REPO_ROOT / "scripts"
GLOSSARY_PATH = CAMPAIGN_DIR / "glossary.yaml"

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


def load_glossary(path: Path | None = None) -> dict:
    with open(path or GLOSSARY_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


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
) -> str:
    """Один вызов DeepSeek (OpenAI-совместимый API). Возвращает текст ответа."""
    import requests  # ленивый импорт: build_prompt/transcribe работают без сети

    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "DEEPSEEK_API_KEY не задан — добавь его в .env (см. .env.example) "
            "или экспортируй переменную окружения."
        )
    payload = {
        "model": os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    resp = requests.post(
        f"{os.environ.get('DEEPSEEK_BASE_URL', 'https://api.deepseek.com')}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=600,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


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


def sorted_by_mtime(paths) -> list[Path]:
    """Сортировка по mtime — отражает порядок записи (хронологию сессии).

    Имена файлов типа «Dh27_06», «Dh27_06-2», «Dh_27_06-3» сортируются по алфавиту
    НЕВЕРНО (часть 2 раньше части 1). mtime же всегда растёт по мере записи.
    """
    return sorted(paths, key=lambda p: p.stat().st_mtime)


def discover_audio(session_dir: Path) -> list[Path]:
    """Все аудиофайлы в папке сессии (без скрытых), в хронологическом порядке записи."""
    files = [
        p
        for p in session_dir.iterdir()
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS and not p.name.startswith(".")
    ]
    return sorted_by_mtime(files)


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
