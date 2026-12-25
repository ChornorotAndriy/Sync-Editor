# Настройка интеграции с GitHub

Экспорт комнаты в Gist работает через OAuth-приложение GitHub. Приложение создаётся один раз,
дальше нужны только две переменные окружения.

## 1. Создать OAuth-приложение

GitHub → **Settings** → **Developer settings** → **OAuth Apps** → **New OAuth App**.

| Поле | Значение |
| --- | --- |
| Application name | Sync Editor |
| Homepage URL | адрес, где развёрнут редактор (для локальной проверки — `http://127.0.0.1:8000`) |
| Authorization callback URL | `http://127.0.0.1:8000/api/github/callback` |

Callback должен совпадать с адресом, на котором реально запущен сервер: приложение строит его из
адреса запроса, поэтому при другом порту или домене поправь поле в настройках приложения.

После создания скопируй **Client secret** — он показывается один раз. **Client ID** уже прописан в
коде (`DEFAULT_CLIENT_ID` в `app/github.py`): это не секрет, он и так виден в адресе авторизации.

Подойдёт и **GitHub App**: в Permissions → **Account permissions** выставь **Gists → Read and write**,
остальные права не нужны, вебхук можно отключить. Redirect URI задаётся в разделе
«Identifying and authorizing users».

## 2. Передать секрет

```powershell
$env:GITHUB_CLIENT_SECRET = "..."
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

```bash
export GITHUB_CLIENT_SECRET=...
python -m uvicorn app.main:app --reload
```

Шаблон лежит в `.env.example`. Секрет хранится только в окружении процесса: в репозиторий он не
попадает и в браузер не отдаётся. Чтобы подключить другое приложение, задай `GITHUB_CLIENT_ID` —
он перекроет значение по умолчанию.

## 3. Как это работает

1. `GET /api/github/login` — сервер генерирует `state`, кладёт его в память и редиректит на
   `https://github.com/login/oauth/authorize` со scope `gist`.
2. GitHub возвращает пользователя на `GET /api/github/callback?code&state`. Неизвестный или уже
   использованный `state` отклоняется с кодом 400.
3. Сервер меняет `code` на токен (`POST https://github.com/login/oauth/access_token`), спрашивает
   `GET https://api.github.com/user` и кладёт в серверную сессию логин, `access_token`,
   `refresh_token` и момент истечения. Браузер получает только cookie `sync_session`
   (`HttpOnly`, `SameSite=Lax`, 12 часов).
4. `POST /api/rooms/{room_id}/gist` создаёт приватный gist (`POST /gists`) или обновляет уже
   привязанный (`PATCH /gists/{id}`). Ссылка сохраняется в SQLite рядом с комнатой.

Если gist комнаты принадлежит другому аккаунту, для текущего пользователя создаётся новый — чужой
gist не перезаписывается.

## Истечение токена и refresh

Если у приложения включено **Expire user authorization tokens** (у GitHub App это галка в разделе
«Identifying and authorizing users»), GitHub выдаёт токен примерно на 8 часов вместе с
`refresh_token`. Сервер обновляет его сам: перед экспортом проверяется срок, и если до истечения
меньше 60 секунд, уходит `POST https://github.com/login/oauth/access_token` с
`grant_type=refresh_token`. Новая пара токенов заменяет старую в той же сессии, повторный вход не
нужен.

Если `refresh_token` не пришёл или GitHub отказался его менять (отозван, истёк, приложение
переустановлено), экспорт вернёт **401** с просьбой войти заново — это единственный случай, когда
пользователю нужно снова нажать «Войти через GitHub».

Без галки expiration токен бессрочный: `expires_in` не приходит, обновление не выполняется.

## Что хранится

| Данные | Где | Сколько живёт |
| --- | --- | --- |
| Токен доступа, refresh-токен и логин | память процесса | до перезапуска сервера |
| `state` OAuth | память процесса | одноразово |
| id, ссылка и владелец gist'а | SQLite, таблица `gists` | постоянно |
| Текст документа | SQLite (CRDT updates) и gist | постоянно |

Сессии не переживают перезапуск: после рестарта нужно войти через GitHub заново.

## Ошибки

| Код | Причина |
| --- | --- |
| 400 | `state` не найден или уже использован |
| 401 | нет сессии, либо токен истёк и обновить его не удалось — нужно пройти `/api/github/login` |
| 502 | GitHub ответил ошибкой (неверный `code`, отозванный токен, лимиты API) |
