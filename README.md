# Sync Editor

Совместный текстовый редактор в реальном времени. Несколько пользователей одновременно редактируют один документ, все правки мгновенно синхронизируются между ними.

Стек: **FastAPI** (Python) + **Vanilla JS** + **Loro** (CRDT, WASM) + **CodeMirror 5**.

## Как это работает

Каждый документ живёт в своей комнате и доступен по адресу `/room/{roomId}`. Текст хранится как CRDT-документ Loro: вместо цельных версий файла хранится поток структурных изменений (updates), поэтому любые два набора правок можно слить без конфликтов «последний победил».

- **CodeMirror** ловит локальные правки и сообщает, что именно изменилось (позиция + удалённый/вставленный текст).
- **Loro** превращает правку в update и коммитит её в свой документ.
- **WebSocket** (`/ws/{room_id}`) доставляет update в базу и остальным подключённым клиентам в комнате.
- **REST + long polling** — fallback-канал: если WebSocket недоступен (прокси, корпоративные сети), клиент опрашивает `/api/rooms/{id}/poll` и забирает всё, что пришло после последнего полученного seq.
- **Presence** — список участников комнаты (имя + цвет), обновляется по WebSocket и через REST, с TTL на стороне сервера.

Порядок всех updates в комнате — монотонный `seq`. «Всё после seq X» отдаёт единый метод `Storage.get_updates_since`, который используется для начальной истории (`/history`), WS catch-up и long polling.

## Запуск

Нужен Python 3.14. Из корня проекта:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Откройте `http://127.0.0.1:8000/`. Приложение создаст комнату и перенаправит в неё. Чтобы открыть уже существующую комнату, перейдите, например, на `http://127.0.0.1:8000/room/demo`.

По умолчанию SQLite хранится в `data/rooms.db`. Для другой базы перед запуском задайте переменную окружения:

```powershell
$env:ROOMS_DB_PATH = "C:\path\to\rooms.db"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

## Тесты

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Автотесты в `tests/` покрывают health, создание и историю комнат, статические страницы, WebSocket history/update, валидацию update и long polling.

Ручная проверка редактора:

1. Откройте `/room/demo` в двух вкладках и войдите под разными именами.
2. Введите и удалите текст в каждой вкладке — изменения должны появляться в другой.
3. Обновите вкладку — текст должен восстановиться.
4. Убедитесь, что в верхней панели отображаются оба пользователя.

## Структура проекта

```
Sync-Editor/
├── app/                    # бэкенд (FastAPI)
│   ├── main.py             # сборка приложения, статика, страницы / и /room/{id}
│   ├── api.py              # REST-эндпоинты /api/... (rooms, history, presence, poll)
│   ├── ws.py               # WebSocket /ws/{room_id}: history, update, presence
│   ├── storage.py          # SQLite: комнаты и updates с seq (Storage)
│   ├── rooms.py            # реестр подключённых WS-клиентов, broadcast
│   ├── presence.py         # presence с TTL (PresenceStore)
│   └── polling.py          # long polling hub (PollHub)
├── static/                 # фронтенд
│   ├── index.html          # страница редактора
│   ├── js/                 # модули: app, ui, editor, loro, api, ws, polling, presence, utils
│   └── vendor/             # сторонние библиотеки (codemirror, loro)
├── tests/                  # pytest: REST, WebSocket, presence и rooms
├── data/rooms.db           # SQLite-база, создаётся при первом запуске (env ROOMS_DB_PATH)
├── pytest.ini              # testpaths и pythonpath для pytest
└── requirements.txt        # зависимости
```

## API

| Метод | Путь | Описание |
|-------|------|----------|
| GET | `/api/health` | health check |
| POST | `/api/rooms` | создать комнату, вернуть `{roomId, createdAt}` |
| GET | `/api/rooms/{room_id}` | информация о комнате + число подключённых клиентов |
| GET | `/api/rooms/{room_id}/history?after=0` | все updates после seq `after` |
| GET | `/api/rooms/{room_id}/presence` | список пользователей комнаты |
| POST | `/api/rooms/{room_id}/presence` | обновить presence (клиент отправляет `{clientId, user}`) |
| GET | `/api/rooms/{room_id}/poll?after=0&timeout=25` | long polling: ждать updates после `after` до `timeout` сек |

WebSocket `/ws/{room_id}`: после `hello` клиент получает `history`, затем live-сообщения `update` и `presence-list`.

## Лицензия

MIT — см. [LICENSE](LICENSE).
