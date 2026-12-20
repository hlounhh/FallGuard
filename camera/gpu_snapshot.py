"""Correlate a one-shot JPEG with its exact authenticated GPU connection."""
import asyncio
import uuid


class SnapshotRequests:
    def __init__(self):
        self.pending = {}

    async def request(self, worker, generation, timeout=5):
        if any(entry[0] is worker for entry in self.pending.values()) or len(self.pending) >= 16:
            return None
        identifier = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[identifier] = (worker, generation, future)
        try:
            await worker['ws'].send_json({'type': 'snapshot', 'request_id': identifier,
                                          'generation': generation})
            return await asyncio.wait_for(future, timeout)
        except (TimeoutError, ConnectionError, RuntimeError):
            return None
        finally:
            self.pending.pop(identifier, None)

    def deliver(self, worker, payload, jpeg, generation):
        entry = self.pending.get(payload.get('request_id'))
        if not entry or entry[0] is not worker or entry[1] != generation:
            return
        if jpeg is not None and (payload.get('generation') != generation or len(jpeg) > 8*1024*1024
                                 or not jpeg.startswith(b'\xff\xd8') or not jpeg.endswith(b'\xff\xd9')):
            jpeg = None
        if not entry[2].done():
            entry[2].set_result(jpeg)
