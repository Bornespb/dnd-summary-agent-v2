# dnd-summary-agent-v2

Автоматизация пайплайна D&D-сессий кампании «Драконий Куш» (= Waterdeep: Dragon Heist):

```
аудио (.m4a) → транскрипция + диаризация → коррекция имён → структурированный конспект
```

Против галлюцинаций — трёхпроходная схема: извлечение фактов с обязательными источниками →
сводка → валидация имён по глоссарию. Глоссарий подаётся на каждом LLM-этапе.

## Структура

```
campaign/
  glossary.yaml            # имена PC/NPC, локации, предметы, заклинания + ASR-алиасы
  wiki_glossary.yaml       # авто-импорт NPC/локаций из вики (генерируется scrape_wiki.py)
  speakers.yaml            # (пример) маппинг SPEAKER_XX → имя
  initial_prompt.example.txt
prompts/
  correct-transcript.md    # коррекция ASR-ошибок по глоссарию
  extract.md               # извлечение фактов с источниками (JSON)
  summarize-part.md        # конспект одной части
  merge-parts.md           # склейка частей
  validate.md              # проверка имён/галлюцинаций/пропусков
scripts/
  pipeline.sh              # входная точка (активирует venv → pipeline.py)
  pipeline.py              # оркестратор: transcribe → correct → summarize
  transcribe.py            # faster-whisper + pyannote-диаризация
  correct.py               # LLM-коррекция
  summarize.py             # extract → summarize → merge → validate
  build_prompt.py          # собрать initial_prompt из глоссария
  extract_names.py         # кандидаты в имена из готовых транскриптов
  scrape_wiki.py           # импорт NPC/локаций из вики → campaign/wiki_glossary.yaml
  common.py                # общие утилиты
```

## Настройка

venv уже собран (Python 3.11, whisperx / faster-whisper / pyannote / torch). Если нужно пересобрать:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Секреты — в `.env` (скопируй из `.env.example`):

```bash
cp .env.example .env
# заполни DEEPSEEK_API_KEY и (для диаризации) HF_TOKEN
```

Для диаризации pyannote требуется HuggingFace-токен **и** принятие лицензии модели
(по умолчанию `pyannote/speaker-diarization-3.1`) на huggingface.co.
Либо `pip install -U "huggingface_hub[cli]"` и `huggingface-cli login`.

## Использование

Одна команда на сессию (в папке сессии лежат 1–3 аудиофайла):

```bash
./scripts/pipeline.sh /Users/Bornespb/Documents/Друконий кусь/27_06_26
```

Или по шагам:

```bash
python scripts/transcribe.py 27_06_26        # аудио → raw_*.txt (+ review_*.txt)
python scripts/correct.py    27_06_26        # raw → corrected_*.txt
python scripts/summarize.py  27_06_26        # corrected → summary.txt + validation_report.txt
```

Флаги транскрипции: `--model large-v3 --min-speakers 6 --max-speakers 8 --no-diarize --compute-type int8`.

## Выход сессии

```
27_06_26/
  *.m4a                  # исходное аудио
  raw_*.txt              # [таймкод] СПИКЕР: текст
  review_*.txt           # сегменты с низкой уверенностью — переслушать точечно
  corrected_*.txt        # после LLM-коррекции имён
  facts_*.json           # извлечённые факты с источниками
  summary_part_N.md      # конспект каждой части
  summary.txt            # финальный конспект
  validation_report.txt  # ошибки имён / галлюцинации / пропуски
  speakers.yaml          # (опционально) маппинг SPEAKER_XX → имя
```

## Рабочий процесс сессии

1. В начале записи — 30-секундная калибровка: каждый игрок называет своего персонажа.
2. Запусти `pipeline.sh`.
3. Открой `review_*.txt` и переслушай только помеченные фрагменты.
4. Заполни `speakers.yaml` в папке сессии (`SPEAKER_00: Мастер`, …), перезапусти
   `transcribe.py` — имена подставятся. Неопознанные спикеры → «Игрок».
5. Прочитай `validation_report.txt` и поправь summary вручную.
6. Новые NPC/предметы/локации добавь в `campaign/glossary.yaml` (с ASR-алиасами).

## Поддержание глоссария

```bash
python scripts/extract_names.py "/Users/Bornespb/Documents/Друконий кусь" \
    --glossary campaign/glossary.yaml --output candidates.txt
```

## Глоссарий из вики кампании

Вики кампании (https://dragonheist.eliriand.ru/ru/npcs) — truth source для NPC и
локаций. Скрипт тянет список NPC и досье каждого, генерирует
`campaign/wiki_glossary.yaml` (русское имя + английский alias + заметка).

```bash
python scripts/scrape_wiki.py
```

`load_glossary()` мержит вики с ручным `glossary.yaml`: ручной приоритетнее, aliases
объединяются. Вики-файл не редактируй вручную — он перезаписывается скриптом; ручные
правки и ASR-алиасы вноси в `glossary.yaml`. В `initial_prompt` для Whisper идёт
только ручной глоссарий (вики слишком объёмен и был бы шумом на этапе распознавания).

## Реалистичные ожидания

6-7 спикеров с одного микрофона — потолок диаризации 50–65%, перекрывающаяся речь —
жёсткий лимит. Цель не идеальный стенографический протокол, а сокращение ручной проверки
с полного переслушивания (2–3 ч) до точечной проверки помеченных сегментов (10–20 мин).
