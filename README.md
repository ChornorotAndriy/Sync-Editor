# Sync Editor

Совместный текстовый редактор в реальном времени. Несколько пользователей одновременно редактируют один документ, все правки мгновенно синхронизируются между ними.

Стек: **FastAPI** (Python) + **Vanilla JS** + **Loro** (CRDT, WASM) + **CodeMirror 5**.

Из GitHub Gist можно открыть файл в новой комнате. Документ комнаты можно сохранить в свой gist.

## Как это работает

Каждый документ живёт в своей комнате и доступен по адресу `/room/{roomId}`. Текст хранится как CRDT-документ Loro: вместо цельных версий файла хранится поток структурных изменений (updates), поэтому любые два набора правок можно слить без конфликтов «последний победил».

- **CodeMirror** ловит локальные правки и сообщает, что именно изменилось (позиция + удалённый/вставленный текст).
- **Loro** превращает правку в update и коммитит её в свой документ.
- **WebSocket** (`/ws/{room_id}`) доставляет update в базу и остальным подключённым клиентам в комнате.
- **REST + long polling** — fallback-канал: если WebSocket недоступен (прокси, корпоративные сети), клиент опрашивает `/api/rooms/{id}/poll` и забирает всё, что пришло после последнего полученного seq.
- **Presence** — список участников комнаты (имя + цвет), обновляется по WebSocket и через REST, с TTL на стороне сервера.

Порядок всех updates в комнате — монотонный `seq`. «Всё после seq X» отдаёт единый метод `Storage.get_updates_since`, который используется для начальной истории (`/history`), WS catch-up и long polling.

## Ограничения

- Размер одного update — до 256 КБ; более крупные сообщения игнорируются.
- Не больше 5 новых комнат в час на один IP; запросы существующей комнаты лимит не тратят. При превышении REST отвечает 429, WebSocket закрывается с кодом 1008.
- Суммарный объём updates комнаты — до 128 МБ. При переполнении WebSocket закрывается с кодом 1008, редактор показывает ошибку и не переподключается.
- История отдаётся страницами: параметр `limit` (по умолчанию 200, максимум 1000), курсор — `after` по seq.
- Комнаты без активности 30 дней удаляются при старте сервера вместе с историей и ссылками на gist.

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

Для клиентских тестов выполните `node --test tests/*.test.mjs` в Node.js 24. Устанавливать пакеты не нужно.

Ручная проверка редактора:

1. Откройте `/room/demo` в двух вкладках и войдите под разными именами.
2. Введите и удалите текст в каждой вкладке — изменения должны появляться в другой.
3. Обновите вкладку — текст должен восстановиться.
4. Убедитесь, что в верхней панели отображаются оба пользователя.

## Интеграция с GitHub

**Импорт из Gist**

1. Войдите в комнату и нажмите «Импорт из Gist» в шапке редактора.
2. Вставьте ссылку вида `https://gist.github.com/имя/id` и нажмите «Показать файлы».
3. Выберите один файл и нажмите «Создать комнату». После входа в новую комнату можно редактировать копию.

Подходят текстовые файлы UTF-8 до 1 МиБ, которые GitHub вернул целиком. Просмотр списка файлов
не расходует лимит комнат. Редактор выбирает подсветку по языку из GitHub или имени файла.
Если язык неизвестен, используется режим «Авто». Переводы строк приводятся к LF.

Текущая комната и исходный gist сохраняются без изменений. Ссылка на новую комнату даёт другим
вошедшим участникам доступ к копии, даже если исходный gist был секретным.

**Сохранить в Gist**

Первое нажатие создаёт отдельный секретный gist в вашем аккаунте. Ссылка появится рядом с кнопкой.
Повторное сохранение из той же комнаты под тем же аккаунтом обновляет этот gist.

Что используется из GitHub:

- OAuth: `https://github.com/login/oauth/authorize` и `https://github.com/login/oauth/access_token`, scope `gist`;
- REST API: `GET /user`, `GET /gists/{id}`, `POST /gists`, `PATCH /gists/{id}`.

Нужны переменные окружения `GITHUB_CLIENT_ID` и `GITHUB_CLIENT_SECRET` — как завести OAuth-приложение
и какой callback URL указать, описано в [docs/github-setup.md](docs/github-setup.md).

Вход через GitHub обязателен: без сессии страницы редактора редиректят на вход, а REST и WebSocket
закрыты (401 / close 1008). Имя участника в списке отображается как «введённое имя (ник GitHub)»;
если имя не введено — просто ник GitHub.

Если у приложения включено «Expire user authorization tokens», сервер сам обновляет токен по
`refresh_token` перед импортом или экспортом. Повторный вход нужен, если обновление невозможно.

Поддержка: [SUPPORT.md](SUPPORT.md).

## Деплой

Публичный экземпляр разворачивается на Fly.io: образ из `Dockerfile`, SQLite на постоянном томе
`rooms_data`, снаружи только HTTPS. Пошагово — в [docs/deploy-fly.md](docs/deploy-fly.md).

## Структура проекта

```
Sync-Editor/
├── app/                    # бэкенд (FastAPI)
│   ├── main.py             # сборка приложения, статика, страницы / и /room/{id}
│   ├── api.py              # REST-эндпоинты /api/... (rooms, history, presence, poll, github, gist)
│   ├── ws.py               # WebSocket /ws/{room_id}: history, update, presence
│   ├── storage.py          # SQLite: комнаты, updates с seq и ссылки на gist (Storage)
│   ├── rooms.py            # реестр подключённых WS-клиентов, broadcast
│   ├── presence.py         # presence с TTL (PresenceStore)
│   ├── polling.py          # long polling hub (PollHub)
│   └── github.py           # GitHub OAuth и работа с Gist API (GitHubClient)
├── static/                 # фронтенд
│   ├── index.html          # страница редактора
│   ├── js/                 # модули: app, ui, editor, language, loro, api, ws, polling, presence, github, gist-import, utils
│   └── vendor/             # сторонние библиотеки (codemirror, loro)
├── tests/                  # pytest: REST, WebSocket, presence, rooms, GitHub
├── docs/github-setup.md    # как завести OAuth-приложение и настроить экспорт
├── docs/deploy-fly.md      # деплой на Fly.io с томом под SQLite
├── data/rooms.db           # SQLite-база, создаётся при первом запуске (env ROOMS_DB_PATH)
├── Dockerfile              # образ для деплоя, база в /data
├── fly.toml                # регион, порт, том rooms_data
├── .dockerignore           # что не попадает в образ
├── .env.example            # шаблон переменных окружения
├── SUPPORT.md              # куда писать за поддержкой
├── pytest.ini              # testpaths и pythonpath для pytest
└── requirements.txt        # зависимости
```

## API

| Метод | Путь | Описание |
|-------|------|----------|
| GET | `/api/health` | health check |
| POST | `/api/rooms` | создать комнату, вернуть `{roomId, createdAt}`. Для импорта передать `initialUpdates` (1–18 обновлений Loro в base64) без `roomId` |
| GET | `/api/rooms/{room_id}` | информация о комнате + число подключённых клиентов |
| GET | `/api/rooms/{room_id}/history?after=0&limit=200` | updates после seq `after` страницами (`limit` до 1000) |
| GET | `/api/rooms/{room_id}/presence` | список пользователей комнаты |
| POST | `/api/rooms/{room_id}/presence` | обновить presence (клиент отправляет `{clientId, user}`) |
| GET | `/api/rooms/{room_id}/poll?after=0&timeout=25` | long polling: ждать updates после `after` до `timeout` сек |
| GET | `/api/github/login` | редирект на GitHub OAuth (scope `gist`) |
| GET | `/api/github/callback?code&state` | обмен кода на токен, сессия в cookie `sync_session` |
| GET | `/api/github/me` | логин вошедшего пользователя, 401 без сессии |
| POST | `/api/github/gist/files` | по `{url}` получить `{files, truncated}` без создания комнаты. У недоступных файлов `content: null` |
| GET | `/api/rooms/{room_id}/gist` | ссылка на gist комнаты или `null` |
| POST | `/api/rooms/{room_id}/gist` | сохранить текст комнаты в gist (`{content, filename}`), 401 без сессии |

WebSocket `/ws/{room_id}`: после `hello` клиент получает `history`, затем live-сообщения `update` и `presence-list`.

## Лицензия

MIT — см. [LICENSE](LICENSE).
