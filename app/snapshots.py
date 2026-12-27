"""Серверные компактные снимки комнаты (report-3, пункт 3).

Первый вход в долгоживущую комнату не должен скачивать и применять каждую
правку: сервер строит полный снимок Loro из доверенного журнала updates, а клиент
догружает только хвост истории от seq снимка.

Гарантии:
- источник истины (таблица updates) не изменяется и не усекается;
- снимок строится только из серверных данных, клиентские снимки не принимаются;
- неполная цепочка CRDT (pending-зависимости) или невалидный блоб -> отказ от
  снимка, клиент получает полную историю как раньше;
- библиотека loro опциональна: без неё новые снимки не строятся (ранее
  сохранённый доверенный снимок остаётся валидным и отдаётся);
- тяжёлая сборка выполняется в рабочем потоке (asyncio.to_thread), не чаще
  одного раза на комнату и глобально не более одной одновременно (512 MB).
"""

import asyncio
import base64
import logging
import threading

try:
    from loro import EncodedBlobMode, ExportMode, LoroDoc

    LORO_AVAILABLE = True
except ImportError:  # библиотека не установлена — базовый случай без снимков
    LORO_AVAILABLE = False

logger = logging.getLogger(__name__)

# мелкие комнаты не компактизируем: полная история и так дешева
SNAPSHOT_MIN_UPDATES = 50
# пересборка только когда хвост заметно вырос, не на каждое изменение
SNAPSHOT_REBUILD_GAP = 100
# предел памяти сборки: комнаты крупнее порога обслуживаются полной историей
SNAPSHOT_MAX_SOURCE_BYTES = 16 * 1024 * 1024

# глобально не более одной сборки одновременно (пик памяти ограничен)
_build_lock = threading.Lock()
# комнаты, где сборка при текущем last_seq уже безуспешна/бесполезна:
# не повторяем тяжёлую работу на каждый запрос; рост истории снова разрешает её
_attempted: dict[str, int] = {}


def build_snapshot(update_base64_list):
    """Собрать полный снимок из упорядоченных по seq апдейтов; None = отказ.

    Отказ безопасен: вызывающий отдаёт прежний снимок или полную историю.
    """
    if not LORO_AVAILABLE or not update_base64_list:
        return None
    try:
        doc = LoroDoc()
        blobs = [base64.b64decode(u, validate=True) for u in update_base64_list]
        status = doc.import_batch(blobs)
        # неполная цепочка: часть операций не применена (нет зависимостей).
        # снимок потерял бы их, а хвост от seq снимка их не содержит — отказ
        if status.pending is not None and not status.pending.is_empty:
            return None
        return _export_checked(doc)
    except (KeyboardInterrupt, SystemExit, GeneratorExit, asyncio.CancelledError):
        # управляющие исключения не глотаем
        raise
    except BaseException:
        # loro-py при ошибке декодирования бросает голый BaseException (не
        # Exception): без этого перехвата падает весь запрос вместо отката
        # к полной истории
        logger.warning("Snapshot build failed; full history fallback", exc_info=True)
        return None


def _export_checked(doc):
    data = doc.export(ExportMode.Snapshot())
    # доверенность снимка подтверждаем декодированием с проверкой checksum
    meta = LoroDoc.decode_import_blob_meta(data, True)
    if meta.mode != EncodedBlobMode.Snapshot or meta.change_num == 0:
        return None
    return data


def build_snapshot_from_base(base_snapshot_base64, update_base64_list):
    if not LORO_AVAILABLE or not update_base64_list:
        return None
    try:
        doc = LoroDoc()
        doc.import_(base64.b64decode(base_snapshot_base64, validate=True))
        blobs = [base64.b64decode(u, validate=True) for u in update_base64_list]
        status = doc.import_batch(blobs)
        if status.pending is not None and not status.pending.is_empty:
            return None
        return _export_checked(doc)
    except (KeyboardInterrupt, SystemExit, GeneratorExit, asyncio.CancelledError):
        raise
    except BaseException:
        logger.warning("Snapshot tail rebuild failed; full history fallback", exc_info=True)
        return None


def get_or_build_snapshot(storage, room_id):
    """Вернуть {"seq": N, "data": base64} или None. Вызывать в рабочем потоке.

    Снимок покрывает все апдейты с seq <= N включительно; клиент догружает
    только хвост seq > N. Параллельные записи во время сборки не мешают:
    снимок фиксируется на прочитанном last_seq, более новые правки — в хвосте.
    """
    generation = storage.room_generation(room_id)
    stored = storage.get_snapshot(room_id)
    last = storage.last_seq(room_id)
    if last == 0:
        return None
    if stored is not None and last - stored["seq"] < SNAPSHOT_REBUILD_GAP:
        return stored
    if stored is None and last < SNAPSHOT_MIN_UPDATES:
        return None
    if not LORO_AVAILABLE:
        return stored
    if storage.room_bytes(room_id) > SNAPSHOT_MAX_SOURCE_BYTES:
        return stored
    if _attempted.get(room_id) == last:
        return stored
    if not _build_lock.acquire(blocking=False):
        # другая сборка уже идёт: отдаём прежний снимок (хвост длиннее) или None
        return stored
    try:
        # после захвата замка перечитываем: соседний поток мог уже пересобрать
        stored = storage.get_snapshot(room_id)
        if stored is not None and last - stored["seq"] < SNAPSHOT_REBUILD_GAP:
            return stored
        data = None
        if stored is not None:
            tail = storage.get_updates_since(room_id, stored["seq"], last - stored["seq"])
            if tail and len(tail) == last - stored["seq"] and tail[-1]["seq"] == last:
                data = build_snapshot_from_base(stored["data"], [row["update"] for row in tail])
        if data is None:
            rows = storage.get_updates_since(room_id, 0, last)
            # журнал append-only и seq непрерывны; расхождение — не рискуем
            if len(rows) != last or rows[-1]["seq"] != last:
                return stored
            data = build_snapshot([row["update"] for row in rows])
        if data is None:
            _attempted[room_id] = last
            return stored
        encoded = base64.b64encode(data).decode("ascii")
        if len(encoded) >= storage.room_bytes(room_id):
            # компакция не даёт выигрыша — не занимаем диск и не гоняем CPU
            _attempted[room_id] = last
            return stored
        if not storage.save_snapshot(room_id, last, encoded, expected_generation=generation):
            return storage.get_snapshot(room_id)
        _attempted.pop(room_id, None)
        return {"seq": last, "data": encoded}
    finally:
        _build_lock.release()


def forget_room(room_id):
    """Сбросить отметку о безуспешной сборке (очистка комнаты)."""
    _attempted.pop(room_id, None)
