# Деплой на Fly.io

Редактор упакован в образ (`Dockerfile`) и рассчитан на постоянный том: SQLite лежит в `/data`,
который монтируется из тома `rooms_data`, поэтому комнаты и ссылки на gist переживают перезапуски.

## 1. Поставить flyctl и войти

Windows (PowerShell):

```powershell
iwr https://fly.io/install.ps1 -useb | iex
fly auth login
```

Другие способы установки — в документации Fly.io: <https://fly.io/docs/flyctl/install/>.

## 2. Создать приложение и том

Имя приложения в `fly.toml` — `sync-editor-chornorotandriy`. Имена глобально уникальны: если занято,
поменяй строку `app = "..."` в `fly.toml` на своё.

```powershell
fly apps create sync-editor-chornorotandriy
fly volumes create rooms_data --size 1 --region fra
```

Том создаётся в том же регионе, что и `primary_region` (`fra`), иначе машина его не увидит.
Регион `waw` Fly закрыла для новых ресурсов, поэтому берём ближайший живой — `fra`; список
доступных регионов показывает `fly platform regions`.

## 3. Секрет и деплой

```powershell
fly secrets set GITHUB_CLIENT_SECRET="настоящий_секрет_из_Client_secrets"
fly deploy
```

`GITHUB_CLIENT_ID` задавать не нужно: он уже в коде (`DEFAULT_CLIENT_ID`). Секрет попадает в
окружение машины, в образ и в репозиторий — нет.

## 4. Callback URL в приложении GitHub

В настройках приложения GitHub (OAuth App или GitHub App) добавь второй redirect URI:

```
https://<имя-приложения>.fly.dev/api/github/callback
```

Локальный `http://127.0.0.1:8000/api/github/callback` можно оставить — GitHub App допускает до 10
адресов, и тогда одна и та же регистрация работает и локально, и на проде.

Fly терминирует TLS на edge и проксирует внутрь по HTTP, поэтому схему для callback приложение
берёт из заголовка `X-Forwarded-Proto` (принимаются только `http` и `https`). Без этого в GitHub
ушёл бы `http://`-адрес, который GitHub для не-localhost не принимает.

## 5. Проверка

```powershell
curl https://<имя-приложения>.fly.dev/api/health
```

Ожидаемо `{"status":"ok"}`. Дальше в браузере: вход через GitHub → «Сохранить в Gist» → ссылка на
gist. Комнаты и ссылки хранятся на томе, а не в контейнере.

## Что важно помнить

- `force_https = true`: снаружи только HTTPS, внутри машина слушает 8080.
- `auto_stop_machines = "stop"` и `min_machines_running = 0`: без трафика машина останавливается и
  не тарифицируется; первый запрос после простоя поднимает её за пару секунд.
- Том один и привязан к региону: масштабировать приложение на несколько машин с одной SQLite-базой
  нельзя — для этого нужна отдельная БД, а не файл.
- Образ собирается из `Dockerfile`; `.dockerignore` не пускает в него `.git`, `.env`, `data/`,
  тесты и логи.
