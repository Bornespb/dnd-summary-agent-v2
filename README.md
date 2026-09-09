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
  summarize.py             # extract → summarize → merge → validate (--extract-only / --summarize-only)
  relabel.py               # SPEAKER_XX → имена по speakers.yaml БЕЗ повторной транскрипции (гейт 1)
  fact_review.py           # приоритизированный лист проверки фактов (гейт 2)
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

Или по шагам (полный автопрогон):

```bash
python scripts/transcribe.py 27_06_26        # аудио → raw_*.txt (+ review_*.txt)
python scripts/correct.py    27_06_26        # raw → corrected_*.txt
python scripts/summarize.py  27_06_26        # corrected → summary.txt + validation_report.txt
```

Или по шагам с гейтами (см. «Рабочий процесс сессии»):

```bash
python scripts/transcribe.py 27_06_26                 # транскрипция + диаризация
python scripts/relabel.py    27_06_26                 # гейт 1: имена спикеров из speakers.yaml
python scripts/correct.py    27_06_26                 # коррекция имён
python scripts/summarize.py  27_06_26 --extract-only  # гейт 2: факты с источниками + [HH:MM:SS]
python scripts/fact_review.py 27_06_26                # лист проверки фактов
# ... человек правит facts_*.json ...
python scripts/summarize.py  27_06_26 --summarize-only  # суммаризация из проверенных фактов
```

Флаги транскрипции: `--model large-v3 --min-speakers 6 --max-speakers 8 --no-diarize --compute-type int8`.
`transcribe.py` НЕ читает HF_TOKEN из окружения — передавай явно: `--hf-token "$HF_TOKEN"`
(или положи сохранённый токен `huggingface-cli login`).

## Выход сессии

```
27_06_26/
  *.m4a                  # исходное аудио
  raw_*.txt              # [таймкод] СПИКЕР: текст
  review_*.txt           # сегменты с низкой уверенностью — переслушать точечно
  corrected_*.txt        # после LLM-коррекции имён
  facts_*.json           # извлечённые факты: source начинается с [HH:MM:SS] — быстрый переход к аудио
  facts_review.txt       # лист проверки фактов (гейт 2)
  summary_part_N.md      # конспект каждой части
  summary.txt            # финальный конспект
  validation_report.txt  # ошибки имён / галлюцинации / пропуски
  speakers.yaml          # (опционально) маппинг SPEAKER_XX → имя
```

## Рабочий процесс сессии (гейты)

Человек участвует только там, где нужен. Цель — минимум правок и переслушиваний:
факты проверяются по цитатам-источникам, а не переслушиванием аудио; правка факта
автоматически чинит итоговое саммари (оно строится строго из фактов).

Гейт 0 — подготовка (до прогона, ~5–10 мин):
- В начале записи — 30-секундная калибровка: каждый игрок называет своего персонажа.
- Добавь в `campaign/glossary.yaml` ожидаемых NPC/локации/предметы (с ASR-алиасами).

[АВТО] Транскрипция + диаризация: `transcribe.py` → `raw_*.txt` + `review_*.txt`.

Гейт 1 — спикеры (~5–10 мин):
- Открой `review_*.txt` — переслушай только помеченные фрагменты, поправь опечатки.
- Заполни `speakers.yaml` (`SPEAKER_03: Тиаго`, …).
- `python scripts/relabel.py <сессия>` — имена подставятся БЕЗ повторной транскрипции
  (исходник с SPEAKER_XX сохраняется в `raw_*.txt.orig`; повторный запуск с исправленным
  маппингом пере-мапит заново).

[АВТО] Коррекция: `correct.py` → `corrected_*.txt`.
[АВТО] Извлечение фактов: `summarize.py <сессия> --extract-only` → `facts_*.json`.

Гейт 2 — факты (~10–20 мин, главная точка проверки):
- `python scripts/fact_review.py <сессия>` → `facts_review.txt`:
  [НЕИЗВЕСТНО]-имена, противоречия (статусы/владельцы), кандидаты в глоссарий,
  цитаты из низкоуверенных сегментов.
- Поправь `facts_*.json` (правки фактов сами дойдут до итогового конспекта).

[АВТО] Суммаризация: `summarize.py <сессия> --summarize-only` → `summary.txt` + `validation_report.txt`.

Гейт 3 — финал (~2–5 мин):
- Прочитай `summary.txt`, поправь стиль/мелочи.
- Новые NPC/предметы/локации добавь в `campaign/glossary.yaml` (с ASR-алиасами) —
  следующая сессия распознает их точнее.

Полный автопрогон без гейтов (для быстрого результата): `./scripts/pipeline.sh <сессия>`.

## Поддержание глоссария

```bash
python scripts/extract_names.py "/Users/Bornespb/Documents/Друконий кусь" \
    --glossary campaign/glossary.yaml --output candidates.txt
```

## Глоссарий из вики кампании

Вики кампании (https://dnd-wdh.eliriand.ru) — truth source для NPC, локаций и
прочих сущностей. Скрипт берёт список всех страниц из `/sitemap.xml` и тянет их
по категориям: NPC (`/mir/personazhi/*`), божества, локации, предметы, организации,
персонажи игроков (`/partiya/*`), справочник о Вотердипе и механики — в
соответствующие секции `campaign/wiki_glossary.yaml` (русское имя + заметка).
Новые страницы в категориях подхватываются автоматически (список всегда из
sitemap), а новые категории получают секцию по имени пути. Англ. alias больше
нет: слаги вики теперь в русской транслитерации, поэтому `aliases` не заполняются.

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
