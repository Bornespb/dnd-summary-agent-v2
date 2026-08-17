# План реализации пайплайна D&D-сессий (дополнение к дизайну от 2026-07-09)

**Дата:** 2026-08-17
**Кампания:** Драконий Куш
**Статус:** анализ + план утверждены, реализация — следующий шаг
**Связанные документы:** 2026-07-09-transcription-pipeline-design.md, 2026-07-09-dnd-session-summary-design.md

## Что уже готово (не переделывать)

- `campaign/glossary.yaml` — имена PC/NPC, локации, предметы, заклинания + ASR-алиасы. Работает.
- `campaign/initial_prompt.example.txt` — шаблон initial_prompt для Whisper. Работает.
- `prompts/correct-transcript.md` — LLM-коррекция ASR-ошибок по глоссарию. Работает.
- `prompts/summarize-part.md` + `prompts/merge-parts.md` — двухэтапная суммаризация. Структурно работает.

## Что НЕ готово (главный разрыв)

Скрипты `scripts/transcribe.py`, `correct.py`, `summarize.py`, `pipeline.sh` из дизайна от 09.07 так и не написаны. Пайплайн работает вручную: Buzz → текст → чат DeepSeek.

## Проблемы, подтверждённые на сессии 27_06_26

1. **ASR-качество.** Имена искажены: Минотавр→«Минутавр», Митантар→«металлтавр», Гром-Ур→«грамур», Тортик→«Торчок». Спикеры не разделены. ~30% файла — внеигровой шум.
2. **Галлюцинации.** В эталонном summary: «Зияющий портал» (вселенная D&D, нет в глоссарии; противоречит строке «У тролльего черепа» того же файла) и «Добряника» (нет в глоссарии, без источника).
3. **Нет автоматизации.** Полное переслушивание каждой сессии.

## Изменения против дизайна от 09.07

1. **Добавлен grounding-слой** в суммаризацию (трёхпроходная схема):
   - Pass 1 `prompts/extract.md` — извлечение фактов с обязательной ссылкой-источником.
   - Pass 2 `prompts/summarize-part.md` — сводка ТОЛЬКО из фактов.
   - Pass 3 `prompts/validate.md` — проверка имён по глоссарию + поиск галлюцинаций/противоречий/пропусков.
2. **Флаги низкой уверенности.** faster-whisper отдаёт per-word confidence — помечать сегменты с низкой уверенностью, чтобы ручная проверка шла точечно, а не по всей записи.
3. **Окружение.** Системный Python 3.9.6 (`/usr/bin/python3`) слишком стар — нужен `brew install python@3.11` + venv.

## Фазы реализации

### Фаза 0 — окружение (разово)
```
brew install python@3.11
python3.11 -m venv ~/dnd-pipeline/venv
source ~/dnd-pipeline/venv/bin/activate
pip install whisperx faster-whisper pyannote.audio
```
Плюс HuggingFace-токен + принятие лицензий `pyannote/speaker-diarization-3.1`, `pyannote/segmentation-3.0`. DeepSeek API-ключ.
Фолбэк по транскрипции: `mlx-whisper` (быстрее на Apple Silicon, меньше зависимостей) + pyannote отдельно.

### Фаза 1 — transcribe.py
whisperx large-v3, lang=ru, VAD, beam_size=5, initial_prompt из glossary.yaml, диаризация pyannote (min=6, max=8). Выход: raw.txt с метками, таймкодами и флагами низкой уверенности.

### Фаза 2 — correct.py
`prompts/correct-transcript.md` + glossary.yaml через DeepSeek. Выход: corrected.txt.

### Фаза 3 — summarize.py
extract → summarize-part → merge-parts → validate. Выход: summary.txt + validation_report.txt.

### Фаза 4 — pipeline.sh
Одна команда: `./scripts/pipeline.sh recordings/session.m4a --session 27_06_26`.

### Фаза 5 — петля обратной связи
После каждой ручной правки дополнять glossary.yaml новыми NPC/предметами/алиасами (помощник: extract_names.py из скилла audio-transcription-pipeline).

## Проверка

Эталон: сессия `27_06_26` (аудио + Buzz-транскрипт + ручное summary).
Метрики: точность имён PC >90% после коррекции; имена в summary отсутствующие в глоссарии = 0; время ручной проверки с 2-3 часов до 10-20 минут.

## Реалистичные ожидания

Полностью убрать ручную проверку нельзя (1 микрофон, 6-7 спикеров, перекрывающаяся речь). Точный спикер из 6 — 50-65%, и это нормально: LLM дотягивает по контексту. Цель — точечная проверка помеченных сегментов вместо полного переслушивания.
