FROM python:3.13-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static

RUN groupadd --gid 10001 sync-editor \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin sync-editor \
    && install -d -m 0750 -o sync-editor -g sync-editor /data \
    && chmod -R go-w /app

ENV ROOMS_DB_PATH=/data/rooms.db PYTHONDONTWRITEBYTECODE=1 \
    SYNC_ENV=production \
    TRUSTED_PROXY_IPS="fdaa::/16,127.0.0.1,::1" \
    FORWARDED_ALLOW_IPS="fdaa::/16,127.0.0.1,::1"
USER 10001:10001
EXPOSE 8080

# --no-access-log: OAuth code/state в query не попадают в журнал запросов
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
