from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager, suppress
import contextvars
from dataclasses import dataclass, field
import hashlib
import logging
import socket
import time

try:
    from .rtsp import CameraError
except ImportError:
    from rtsp import CameraError


log = logging.getLogger(__name__)


def retrieve_task(task):
    if not task.cancelled():
        task.exception()


class ChannelQueue:
    """A slow/closed RTSP client must never block the shared PTCP reader."""
    def __init__(self, queue):
        self.queue = queue
        self.closed = False

    async def put(self, data):
        if self.closed:
            return
        if data is not None:
            try:
                self.queue.put_nowait(data)
                return
            except asyncio.QueueFull:
                pass
        self.closed = True
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(None)

    def __getattr__(self, name):
        return getattr(self.queue, name)


class ChannelQueues(dict):
    def __setitem__(self, realm, queue):
        super().__setitem__(realm, ChannelQueue(queue))


class OrderedPeer:
    """Acknowledge only contiguous PTCP bytes, preserving UDP reordering."""
    def __init__(self, peer, module, *, gap_timeout=3, has_clients=None):
        self.peer, self.module = peer, module
        self.pending = {}
        self.gap_since = None
        self.gap_ack_at = None
        self.gap_timeout = gap_timeout
        self.has_clients = has_clients

    def __getattr__(self, name):
        return getattr(self.peer, name)

    async def read_packet(self, *, timeout=None):
        invalid_deadline = None
        invalid_packets = 0
        while True:
            expected = self.session.recv
            if expected in self.pending:
                packet = self.pending.pop(expected)
            else:
                remaining = timeout
                if self.gap_since is not None:
                    budget = self.gap_timeout - (time.monotonic() - self.gap_since)
                    if budget <= 0:
                        raise TimeoutError('PTCP receive gap did not recover')
                    remaining = budget if remaining is None else min(remaining, budget)
                retry_ack = self.gap_since is not None and remaining is not None and remaining > .12
                idle_ack = self.gap_since is None and timeout is None and self.has_clients is not None
                wait = .12 if retry_ack else .32 if idle_ack else remaining
                if invalid_deadline is not None:
                    recovery_budget = invalid_deadline - time.monotonic()
                    if recovery_budget <= 0:
                        raise TimeoutError('PTCP did not recover after an invalid datagram')
                    wait = recovery_budget if wait is None else min(wait, recovery_budget)
                try:
                    datagram = await self.udp.recv(timeout=wait)
                except TimeoutError:
                    if not retry_ack and not idle_ack:
                        raise
                                                                           
                                                                              
                    if retry_ack or self.has_clients():
                        await self.send_body(self.module.PTCPBody.empty())
                    self.gap_ack_at = time.monotonic()
                    continue
                try:
                    packet = self.module.PTCPPacket.parse(datagram)
                except ValueError:
                    invalid_packets += 1
                    if invalid_packets >= 8:
                        raise OSError('Too many invalid PTCP datagrams') from None
                    if invalid_deadline is None:
                        invalid_deadline = time.monotonic() + min(.7, timeout if timeout is not None else .7)
                                                                               
                        await self.send_body(self.module.PTCPBody.empty())
                    continue
            size = packet.body.wire_len
            if not size:
                self.session.last_duplicate = False
                return packet
            if packet.sent > expected:
                self.pending.setdefault(packet.sent, packet)
                if len(self.pending) > 1024 or packet.sent - expected > 2 * 1024 * 1024:
                    raise OSError('PTCP receive gap exceeded buffer limit')
                if self.gap_since is None:
                    self.gap_since = time.monotonic()
                                                                         
                now = time.monotonic()
                if self.gap_ack_at is None or now - self.gap_ack_at >= .04:
                    await self.send_body(self.module.PTCPBody.empty())
                    self.gap_ack_at = now
                continue
            if packet.sent < expected < packet.sent + size:
                raise OSError('Overlapping PTCP receive data')
            async with self.lock:
                self.session.observe(packet)
            if not self.pending:
                self.gap_since = None
                self.gap_ack_at = None
            elif self.session.recv > expected:
                                                                       
                self.gap_since = time.monotonic()
                self.gap_ack_at = None
            return packet


@dataclass
class Tunnel:
    server: asyncio.Server
    ptcp: object
    tasks: list[asyncio.Task]
    clients: set[asyncio.Task] = field(default_factory=set)
    writers: set[asyncio.StreamWriter] = field(default_factory=set)
    users: int = 0
    touched: float = field(default_factory=time.monotonic)
    closing: bool = field(default=False, init=False)
    _close_task: asyncio.Task | None = field(default=None, init=False, repr=False)
    _port: int = field(init=False)

    def __post_init__(self):
        self._port = self.server.sockets[0].getsockname()[1]
        for task in self.tasks:
            task.add_done_callback(self.transport_done)

    @property
    def port(self):
        return self._port

    @property
    def healthy(self):
        return not self.closing and self.server.is_serving() and all(not task.done() for task in self.tasks)

    def transport_done(self, task):
        error = None if task.cancelled() else task.exception()
        if not self.closing:
            log.warning("P2P transport ended task=%s type=%s", task.get_name(),
                        type(error).__name__ if error else "closed")
            self.begin_close()

    def begin_close(self):
        if self._close_task is None:
            self.closing = True
            self.server.close()
            self.ptcp.udp.close()
            for writer in tuple(self.writers):
                writer.close()
            if close_clients := getattr(self.server, 'close_clients', None):
                close_clients()
            self._close_task = asyncio.create_task(self._finish_close(), name='bridge-tunnel-cleanup')
            self._close_task.add_done_callback(retrieve_task)
        return self._close_task

    async def close(self):
                                                                             
        await asyncio.shield(self.begin_close())

    async def _finish_close(self):
        all_tasks = [*self.tasks, *self.clients]
        for task in all_tasks:
            task.cancel()
        if all_tasks:
            done, pending = await asyncio.wait(all_tasks, timeout=2)
            for task in done:
                if not task.cancelled():
                    task.exception()
            for task in pending:
                task.cancel()
                task.add_done_callback(retrieve_task)
                                                                         
                                                                                
        with suppress(TimeoutError, OSError):
            await asyncio.wait_for(self.server.wait_closed(), timeout=2)
        for writer in tuple(self.writers):
            writer.transport.abort()
        if abort_clients := getattr(self.server, 'abort_clients', None):
            abort_clients()


class Engine:
    REVISION = 'p2p-shared-direct-16'

    def __init__(self, module, *, max_tunnels=8):
        self.module = module
        self.max_tunnels = max_tunnels
        self.entries: dict[str, Tunnel] = {}
        self.lock = asyncio.Lock()
        self.handshakes = asyncio.Semaphore(2)
        self.opening: dict[str, asyncio.Task] = {}
        self.retiring: set[asyncio.Task] = set()
        self.retries: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self.peers = contextvars.ContextVar("bridge_udp_peers", default=None)
        original = module.AsyncUdpPeer
        collection = self.peers

        class TrackedPeer(original):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                current = collection.get()
                if current is not None:
                    current.append(self)

        module.AsyncUdpPeer = TrackedPeer

    def key(self, account, camera):
                                                                           
        text = f"{account}:{camera['serial']}:{camera['password']}:{camera['auth_type']}:{camera['mode']}:{camera.get('transport','rtsp')}"
        return hashlib.sha256(text.encode()).hexdigest()

    async def establish(self, camera):
                                                                          
        modes = [True, False] if camera["mode"] == "auto" else [camera["mode"] == "relay"]
        for relay in modes:
            async with self.handshakes:
                peers = []
                token = self.peers.set(peers)
                ptcp = None
                connected = False
                try:
                    async with asyncio.timeout(camera.get("handshake_seconds", 45)):
                        ptcp = await self.module.p2p_handshake(
                            camera["serial"], dtype=camera["auth_type"], username="admin",
                            password=camera["password"], relay_mode=relay, debug=False)
                    entry = await self.listen(ptcp, 8086 if camera.get("transport") == "xav" else 554)
                    connected = True
                    return entry
                except (TimeoutError, OSError, RuntimeError, ValueError, KeyError, AssertionError):
                    pass
                finally:
                    self.peers.reset(token)
                    for peer in peers:
                        if not connected or peer is not ptcp.udp:
                            peer.close()
        raise CameraError("p2p_unavailable")

    async def open_camera(self, key, camera):
        delay, retry_at = self.retries.get(key, (.2, 0.))
        remaining = retry_at - time.monotonic()
        if remaining > 0:
            await asyncio.sleep(remaining)
        try:
            entry = await self.establish(camera)
        except CameraError:
            delay = min(delay * 2, 4.)
            self.retries[key] = (delay, time.monotonic() + delay)
            self.retries.move_to_end(key)
            if len(self.retries) > 128:
                self.retries.popitem(last=False)
            raise
        self.retries.pop(key, None)
        return entry

    def retire(self, entry):
        cleanup = entry.begin_close()
        self.retiring.add(cleanup)
        cleanup.add_done_callback(self.retiring.discard)
        return cleanup

    async def listen(self, ptcp, remote_port=554):
        clients = set()
        if hasattr(ptcp.udp, "sock"):
            with suppress(OSError):
                ptcp.udp.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
        if hasattr(self.module, 'PTCPPacket'):
            ptcp = OrderedPeer(ptcp, self.module, has_clients=lambda: bool(clients))
        transport = self.module.DHP2PTunnel(ptcp, remote_port, debug=False)
        transport.queues = ChannelQueues()
        writers = set()
        entry = None

        async def accept(reader, writer):
            task = asyncio.current_task()
            clients.add(task)
            writers.add(writer)
            try:
                if entry is not None and not entry.closing:
                    await transport._accept_client(reader, writer)
            except (OSError, RuntimeError, TimeoutError, asyncio.IncompleteReadError):
                pass
            finally:
                writer.close()
                with suppress(OSError, TimeoutError):
                    await asyncio.wait_for(writer.wait_closed(), timeout=1)
                clients.discard(task)
                writers.discard(writer)

        server = await asyncio.start_server(accept, "127.0.0.1", 0, limit=65536, start_serving=False)
        tasks = [asyncio.create_task(transport._ptcp_reader(), name='bridge-ptcp-reader'),
                 asyncio.create_task(transport._heartbeat(), name='bridge-ptcp-heartbeat')]
        entry = Tunnel(server, ptcp, tasks, clients, writers)
        try:
            await server.start_serving()
            return entry
        except BaseException:
            await entry.close()
            raise

    @asynccontextmanager
    async def acquire(self, account, camera):
        key = self.key(account, camera)
        async with self.lock:
            entry = self.entries.get(key)
            if entry and not entry.healthy:
                self.entries.pop(key, None)
                self.retire(entry)
                entry = None
            if entry is None:
                if key not in self.opening:
                    if len(self.entries) + len(self.opening) >= self.max_tunnels:
                        idle = [(k, v) for k, v in self.entries.items() if not v.users]
                        if not idle:
                            raise CameraError("bridge_at_capacity")
                        evict, old = min(idle, key=lambda item: item[1].touched)
                        self.entries.pop(evict)
                        self.retire(old)
                    self.opening[key] = asyncio.create_task(self.open_camera(key, camera))
                    self.opening[key].add_done_callback(retrieve_task)
                opening = self.opening[key]
            else:
                opening = None
                entry.users += 1
        if opening:
            try:
                entry = await asyncio.shield(opening)
                async with self.lock:
                    current = self.entries.get(key)
                    if (not entry.healthy or (current is not None and current is not entry)
                            or (current is None and self.opening.get(key) is not opening)):
                        raise CameraError("p2p_unavailable")
                    self.entries[key] = entry
                    entry.users += 1
            finally:
                                                                                
                if opening.done():
                    async with self.lock:
                        if self.opening.get(key) is opening:
                            self.opening.pop(key)
        try:
            yield entry.port
        finally:
            entry.users -= 1
            entry.touched = time.monotonic()

    async def sweep(self):
        async with self.lock:
            for key, entry in list(self.entries.items()):
                if not entry.healthy or (not entry.users and time.monotonic() - entry.touched > 90):
                    self.entries.pop(key, None)
                    self.retire(entry)
            for key, task in list(self.opening.items()):
                if task.done():
                    self.opening.pop(key)
                    if task.cancelled():
                        continue
                    try:
                        entry = task.result()
                        if not entry.healthy:
                            self.retire(entry)
                        elif key not in self.entries:
                            self.entries[key] = entry
                    except Exception:
                        pass

    async def invalidate(self, account, camera, port):
        """Discard only the stalled generation observed by this consumer."""
        key = self.key(account,camera)
        async with self.lock:
            entry = self.entries.get(key)
            if entry is None or entry.port != port or (entry.users > 1 and entry.healthy):
                return
            self.entries.pop(key)
            cleanup = self.retire(entry)
        await asyncio.shield(cleanup)

    async def probe(self):
        peer = self.module.AsyncUdpPeer()
        try:
            async with asyncio.timeout(12):
                await peer.connect(self.module.MAIN_SERVER, self.module.MAIN_PORT)
                reply = await self.module.request(peer, "/probe/p2psrv", self.module.CSeq(), allow_error=True)
                return {"udp_reachable": True, "provider_status": reply.code}
        except Exception:
            return {"udp_reachable": False, "error": "provider_udp_no_response"}
        finally:
            peer.close()

    async def close(self):
        for task in self.opening.values():
            task.cancel()
        results = await asyncio.gather(*self.opening.values(), return_exceptions=True)
        self.opening.clear()
        for value in results:
            if isinstance(value, Tunnel) and value not in self.entries.values():
                await value.close()
        for entry in self.entries.values():
            await entry.close()
        await asyncio.gather(*self.retiring, return_exceptions=True)
        self.entries.clear()
        self.retries.clear()
