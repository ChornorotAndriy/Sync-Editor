class RoomRegistry:
    def __init__(self):
        self._rooms = {}

    def add_client(self, room_id, client_id, websocket, user):
        room = self._rooms.setdefault(room_id, {})
        room[client_id] = {"ws": websocket, "user": user}

    def remove_client(self, room_id, client_id):
        room = self._rooms.get(room_id)
        if room is None:
            return False
        room.pop(client_id, None)
        if not room:
            del self._rooms[room_id]
        return True

    def get_clients(self, room_id):
        room = self._rooms.get(room_id)
        if room is None:
            return {}
        return dict(room)

    def clients_count(self, room_id):
        room = self._rooms.get(room_id)
        if room is None:
            return 0
        return len(room)

    async def broadcast(self, room_id, message, exclude_client_id=None):
        for client_id, info in self.get_clients(room_id).items():
            if exclude_client_id is not None and client_id == exclude_client_id:
                continue
            try:
                await info["ws"].send_json(message)
            except Exception:
                # битое соединение уберётся через собственный disconnect
                pass
