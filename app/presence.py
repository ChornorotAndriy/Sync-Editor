import time

PRESENCE_TTL_SECONDS = 30.0


class PresenceStore:
    def __init__(self, ttl_seconds=PRESENCE_TTL_SECONDS):
        self._ttl = ttl_seconds
        self._rooms = {}

    def update(self, room_id, client_id, user):
        room = self._rooms.setdefault(room_id, {})
        room[client_id] = {
            "name": user.get("name", ""),
            "color": user.get("color", "#888888"),
            "last_seen": time.monotonic(),
        }

    def remove(self, room_id, client_id):
        room = self._rooms.get(room_id)
        if room is None:
            return
        room.pop(client_id, None)
        if not room:
            del self._rooms[room_id]

    def get_users(self, room_id):
        room = self._rooms.get(room_id)
        if room is None:
            return []
        now = time.monotonic()
        users = []
        expired = []
        for client_id, info in room.items():
            if now - info["last_seen"] > self._ttl:
                expired.append(client_id)
                continue
            users.append(
                {"clientId": client_id, "name": info["name"], "color": info["color"]}
            )
        for client_id in expired:
            del room[client_id]
        if not room:
            del self._rooms[room_id]
        return users
