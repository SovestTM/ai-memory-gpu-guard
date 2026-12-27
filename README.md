# AI-Memory GPU Guard

**Единый автономный арбитр видеопамяти для локальных ИИ-моделей на Windows.**

Когда запускается игра или другое GPU-приложение, arbiter сам находит локальные ИИ-рантаймы, освобождает VRAM и не разрешает моделям загрузиться обратно до выхода приложения. После освобождения GPU модели возвращаются автоматически или лениво по следующему запросу.

> Версия **2.0.2** · Windows 10/11 · Python 3.10+ · только стандартная библиотека Python · лицензия [MIT](./LICENSE)

Версия `2.0.2` (27.12.2026) синхронизирует номер с обновлением совместимости
интеграции AI-Memory для DSH `0.4.0-rc.1`. Автономная логика арбитра `2.0.1`
не менялась; приведённые ниже длительные проверки выполнялись на `2.0.1`.

## Зачем

Локальный Whisper, Qwen, llama.cpp или другой инференс-движок удобно держать тёплым — до первого запуска игры. На 8‑ГБ карте несколько моделей легко занимают почти всю VRAM, и игра начинает свопить память или падать с OOM. Ручной список «что выгрузить» быстро устаревает.

GPU Guard решает это как отдельный небольшой процесс-арбитр:

- **не ведёт ручной реестр моделей** — распознаёт движки по исполняемому файлу и командной строке;
- **сначала запрещает новые загрузки**, затем выгружает уже работающие модели;
- **работает вне клиентского приложения** — переживает закрытие и перезапуск DSH, Telegram-бота, другого лаунчера;
- **имеет аренду GPU для короткоживущих воркеров** — GPU‑Whisper, транскрибация, пакетные задачи;
- **не трогает CPU-модели** — например, Silero TTS остаётся доступной во время игры;
- **имеет понятный откат и минимум зависимостей**.

## Быстрый старт

Нужны Windows 10/11 и Python 3.10+.

```powershell
git clone https://github.com/SovestTM/ai-memory-gpu-guard.git
cd ai-memory-gpu-guard
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Установщик создаёт задачу планировщика **`GpuGuard-Arbiter`** (запуск при входе в Windows, автоперезапуск при сбое) и сразу её запускает. Файлы журнала, статус, endpoint и локальный токен появляются в `%LOCALAPPDATA%\GpuGuard`.

Проверить состояние:

```powershell
python .\client\gpu_guard_client.py
python .\client\gpu_guard_client.py --json
```

Пример вывода:

```text
Арбитр GPU 2.0.2: свободна
Монитор: running; удержание: False; удержание с: None
  ИИ-модель: DSH Whisper large-v3-turbo (dsh-whisper), PID 1234, 1648.9 МиБ
  ИИ-модель: Jan / llama.cpp worker (jan), PID 5678, 3159.0 МиБ
```

Удалить задачу и остановить арбитра:

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall.ps1
```

## Как это работает

```mermaid
flowchart LR
    A[Windows GPU counters] --> B[Autonomous arbiter daemon]
    B -->|hold| C[DSH / app provider adapter]
    B -->|tray Quit, bounded fallback| D[Jan Desktop]
    B -->|revoke lease| E[Short-lived GPU worker]
    F[Any model launcher] -->|acquire / bind lease| B
    B --> G[status.json + authenticated API]
```

1. Настольный процесс `daemon/gpu_guard_daemon.py` читает счётчики Windows `GPU Process Memory` и `GPU Adapter Memory`, сопоставляет PID с именем, путём и командной строкой.
2. Новый неисключённый процесс с выделенной VRAM от 384 МиБ становится foreground‑кандидатом. Это эвристика, не требующая списка игр.
3. Арбитр сразу публикует удержание и запускает выгрузку. **Медленное закрытие одного приложения не блокирует остальные.**
4. Активные аренды короткоживущих GPU‑воркеров отзываются, их процессы завершаются. Jan закрывается командой трея **Quit**; если под игрой UI‑автоматизация недоступна, через `janGracefulTimeoutMs` применяется ограниченный по времени fallback.
5. Пока удержание активно, новые аренды не выдаются, а повторно появившиеся ИИ‑рантаймы снова выгружаются.
6. Когда foreground‑приложений нет в течение `releaseDelayMs`, удержание снимается: адаптеры возвращают модели, а после аварийного закрытия Jan остаётся закрытым до следующего запроса.

## Автообнаружение

Распознаётся **рантайм**, а не конкретный файл модели. Новые модели внутри знакомого движка не требуют настройки.

- Исполняемые файлы: `jan-llama-worker.exe`, `llama-server.exe`, `llama-cli.exe`, `ollama_llama_server.exe`, `whisper-server.exe`, `whisper-cli.exe`, `koboldcpp.exe`, `text-generation-launcher.exe`, `sdcpp.exe`, `comfyui.exe`.
- Python/Node/uv‑процессы по командной строке: `faster-whisper`/`WhisperModel`, DSH voice worker (`--role whisper`), `llama_cpp`, vLLM, Transformers, PyTorch CUDA, Diffusers/Stable Diffusion/ComfyUI, ONNX Runtime/TensorRT, Text Generation Inference/KoboldCpp.
- CPU‑воркер Silero TTS намеренно исключён из автообнаружения.

Найденные модели видны в поле `discoveredModels` статуса. Явно распознанный ИИ‑рантайм не считается игрой и не вызывает удержание на самого себя.

### Граница автообнаружения

Это набор инженерных сигнатур, а не универсальный детектор «любого ИИ». Совершенно новый неизвестный исполняемый файл без знакомых признаков будет считаться GPU‑приложением, а не управляемой моделью. Если появляется новый движок — добавьте его сигнатуру в `classify_ai_process()` и тест. Для собственных клиентов предпочтительнее явная аренда: она работает независимо от эвристики.

## Интеграция своих моделей и воркеров

Клиент — [client/gpu_guard_client.py](./client/gpu_guard_client.py), только стандартная библиотека.

### Проверка перед долгоживущей моделью

```python
import gpu_guard_client as guard

allowed, why = guard.gpu_allowed("my-local-model")
if not allowed:
    raise RuntimeError(f"Локальная модель отложена: {why}")
# только теперь запускайте модель на GPU
```

Если арбитр недоступен или монитор не работает, `gpu_allowed()` возвращает `False`: GPU‑работа fail‑closed.

### Короткоживущий GPU‑воркер: аренда и привязка PID

```python
lease = guard.acquire_lease(consumer="my-transcriber", estimated_mib=1800)
if not lease.get("granted"):
    # GPU занята игрой — отложить задачу, не запуская воркер
    ...
lease_id = lease["lease_id"]
env = {**os.environ, "GPU_GUARD_LEASE": lease_id}
proc = subprocess.Popen(worker_command, env=env)
try:
    guard.bind_process(lease_id, proc.pid)
    proc.wait()
finally:
    guard.release_lease(lease_id)
```

В самом дочернем процессе **до импорта torch/faster-whisper**:

```python
import os
import gpu_guard_client as guard

lease_id = os.environ["GPU_GUARD_LEASE"]
result = guard.bind_process(lease_id)
if not result.get("ok"):
    raise SystemExit("GPU guard denied worker launch")
# только теперь import torch / faster_whisper и загрузка модели
```

Пока аренда активна, PID воркера исключён из foreground‑кандидатов. При старте игры арбитр отзывает аренду и завершает только этот воркер. После освобождения GPU следующая задача снова получит аренду.

## API и статус

- `GET /health` — версия, PID.
- `GET /v1/status` — полный снимок: `held`, `reason`, `tracked`, `discoveredModels`, `leases`, `revokedLeases`, `lastEvictResults`, `jan`, `providers`, `evictionInProgress`, `config`.
- `POST /v1/admit`, `/v1/lease/acquire`, `/v1/lease/bind`, `/v1/lease/heartbeat`, `/v1/lease/release`.
- `POST /v1/providers` — адаптер сообщает состояние управляемых им моделей; `POST /v1/config` — параметры.

Управляющие запросы требуют заголовок `X-GPU-Guard-Token`. Арбитр слушает только `127.0.0.1`; токен генерируется локально и лежит в каталоге runtime. Публичного сетевого доступа нет.

## Настройки

| Параметр | По умолчанию | Назначение |
|---|---:|---|
| `enabled` | `true` | Монитор и удержание |
| `dryRun` | `false` | Только записывать кандидатов, не выгружать |
| `pollIntervalMs` | `2000` | Период опроса GPU-счётчиков Windows |
| `minProcessMemoryMiB` | `384` | Порог выделенной VRAM для foreground-кандидата |
| `releaseDelayMs` | `5000` | Пауза перед возвратом моделей |
| `watchNames` | `[]` | Имена EXE, считающиеся игрой при любой памяти; поддерживается `*` |
| `excludeNames` | `[]` | Дополнительные исключения из foreground-кандидатов |
| `includeDefaultExclusions` | `true` | Исключать рабочий стол, браузеры, Steam, сам Task Manager и т. п. |
| `restartJanOnRelease` | `true` | Перезапускать Jan после чистого закрытия арбитром |
| `janGracefulTimeoutMs` | `6000` | Ожидание Quit Jan; после таймаута — аварийный fallback и ленивое возвращение |

Установщик принимает `-RuntimeDir`, `-Port`, `-PollIntervalMs`, `-PythonPath`, `-NoStart`, `-TaskName`. Для отдельного запуска без задачи:

```powershell
python .\daemon\gpu_guard_daemon.py --runtime-dir "$env:LOCALAPPDATA\GpuGuard" --port 49317 --poll-interval-ms 2000
```

## Что уже проверено

Проверки выполнены на Windows 11, NVIDIA RTX 2060 Super 8 ГБ, Jan Desktop 0.8.8 (llama.cpp b11669), DSH Whisper large-v3-turbo и faster-whisper 1.2.1.

- **Настоящие игры.** Несколько запусков CS2 и Shivers автоматически поднимали удержание и корректно его снимали.
- **Первый реальный прогон вскрыл дефект:** закрытие Jan через UI‑автоматизацию зависло под игрой на 12 с и из‑за общей блокировки задержало выгрузку Whisper. Исправлено в `2.0.1`: удержание публикуется сразу, Jan закрывается параллельно.
- **На `2.0.1`:** в двух реальных запусках CS2 DSH Whisper освободил VRAM через **0,152 с** и **0,278 с** после обнаружения игры, а после выхода вернулся. Зависшего удержания не было.
- **Реальная расшифровка:** аренда выдана до запуска, PID привязан до импорта модели, GPU‑воркер автоматически распознан как `faster-whisper`, расшифровка заняла ~3,6 с, аренда освобождена.
- **Медленный Jan не блокирует статус:** автотест с задержкой закрытия 0,25 с подтверждает публикацию удержания менее чем за 0,15 с.
- **Набор тестов:** 11 Python‑тестов ядра; в полной AI‑Memory дополнительно 22 JS‑теста интеграций. Запуск: `python .\tests\test_arbiter.py`.

## Ограничения и безопасность

- Проект **Windows‑ориентированный**: используются счётчики производительности Windows, PowerShell и задания планировщика.
- Jan управляется через штатное меню трея. Это зависит от версии Jan и рабочего стола. Под полноэкранной игрой меню обычно недоступно, поэтому срабатывает аварийное завершение. При этом незавершённый ответ и свежий KV‑кэш Jan могут не сохраниться. После аварийного закрытия автоматический перезапуск намеренно пропускается, чтобы запоздавшие события интерфейса не закрыли новое окно; Jan возвращается при следующем запросе.
- Для неизвестного рантайма без API выгрузки арбитр может только завершить его процесс; состояние такого воркера не сохраняется.
- Автообнаружение и порог 384 МиБ — эвристика. Настройте `watchNames` / `excludeNames`, если ваша игра или фоновое приложение ведёт себя иначе.
- Арбитр координирует сотрудничающие приложения. Он не является драйвером, гипервизором или механизмом защиты от вредоносного кода и не может помешать произвольной программе запустить CUDA в обход API.
- Никакой телеметрии и сетевых запросов: только loopback и локальные файлы состояния.

## Структура репозитория

```text
daemon/gpu_guard_daemon.py   автономный арбитр, HTTP API, обнаружение, выгрузка
daemon/jan_tray_quit.ps1     штатный Quit Jan через трей
monitor.ps1                  Windows GPU-счётчики → JSON-поток
client/gpu_guard_client.py   stdlib-клиент: статус, допуск, аренда
tests/test_arbiter.py        регрессионные тесты ядра
install.ps1 / uninstall.ps1  задача планировщика Windows
CHANGELOG.md                 история версий
LICENSE                      MIT, © 2026 SovestTM
```

## Автор и лицензия

Автор, владелец и сопровождающий проекта — **SovestTM**.

Код распространяется по лицензии [MIT](./LICENSE), © 2026 SovestTM. Проект развивается в экосистеме личной базы **AI-Memory**; сторонние Jan, DeepSeek Harness, Whisper, Qwen, Silero и другие продукты не входят в репозиторий и принадлежат своим правообладателям.

Вопросы, идеи и сигнатуры новых рантаймов — через GitHub Issues. Если присылаете фрагмент лога, сначала удалите личные пути, имена пользователей и содержимое моделей.
