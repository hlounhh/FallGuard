"""Authenticated HTTPS/XAV camera streams over the account's P2P tunnel."""
import asyncio
from contextlib import asynccontextmanager, suppress
import hashlib
import logging
import ssl
import time
from urllib.parse import quote

import aiohttp
import imageio_ffmpeg
from aiohttp import web

try:
    from .rtsp import CameraError, authorization
except ImportError:
    from rtsp import CameraError, authorization

XAV_START_TIMEOUT = 15
XAV_STALL_TIMEOUT = 5
XAV_BOOTSTRAP_MAX_AGE = 0.9


@asynccontextmanager
async def stream(port, camera, subtype=0):
    target = f"/live/realmonitor.xav?channel=1&subtype={subtype}&audioType=1&proto=Private3"
    url = f"https://127.0.0.1:{port}{target}"
                                                                            
                                                                                   
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection("127.0.0.1", port, ssl=context, server_hostname="localhost"), 10)
    try:
        certificate = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()
    fingerprint = hashlib.sha256(certificate).hexdigest()
    if camera.get("tls_fingerprint") and camera["tls_fingerprint"] != fingerprint:
        raise CameraError("camera_certificate_changed")
    timeout = aiohttp.ClientTimeout(total=None, connect=12, sock_read=12)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        pin = aiohttp.Fingerprint(bytes.fromhex(fingerprint))
        async with session.get(url, ssl=pin, allow_redirects=False) as challenge:
            if challenge.status != 401:
                raise CameraError("xav_unavailable")
            digest = authorization(challenge.headers.get("WWW-Authenticate", ""), "GET",
                                   target, "admin", camera["password"])
        async with session.get(url, ssl=pin, allow_redirects=False,
                               headers={"Authorization": digest}) as response:
            if response.status in (401, 403):
                raise CameraError("device_password_rejected")
            if response.status != 200 or "video/x-xav" not in response.headers.get("Content-Type", ""):
                raise CameraError("xav_unavailable")
            camera["tls_fingerprint"] = fingerprint
            yield response.content


async def feed(reader, writer):
    header = bytearray()
    try:
        while chunk := await reader.read(32768):
            header.extend(chunk)
            start = header.find(b"DHAV")
            if start >= 0:
                writer.write(header[start:])
                await writer.drain()
                break
            if len(header) > 65536:
                raise CameraError("invalid_xav_stream")
        else:
            raise CameraError("invalid_xav_stream")
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
    finally:
        writer.close()


async def verify(port, camera):
    async with stream(port, camera) as reader:
        header = bytearray()
        while len(header) < 65536:
            chunk = await reader.read(8192)
            if not chunk:
                break
            header.extend(chunk)
            if b"DHAV" in header:
                return
    raise CameraError("invalid_xav_stream")


@asynccontextmanager
async def mpegts(port, camera):
    if camera.get("transport") != "xav":
        uri = f"rtsp://admin:{quote(camera['password'],safe='')}@127.0.0.1:{port}/cam/realmonitor?channel=1&subtype=0"
        process = await asyncio.create_subprocess_exec(
            imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "error",
            "-rtsp_transport", "tcp", "-timeout", "6000000", "-max_delay", "0",
            "-reorder_queue_size", "0", "-analyzeduration", "100000", "-probesize", "262144",
            "-i", uri, "-map", "0:v:0", "-an", "-c:v", "copy",
            "-mpegts_flags", "+resend_headers", "-muxdelay", "0", "-flush_packets", "1",
            "-f", "mpegts", "pipe:1", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            yield process.stdout
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
            await process.communicate()
        return
    async with stream(port, camera, camera.get('preview_subtype',0)) as reader:
        process = await asyncio.create_subprocess_exec(
            imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
            "-analyzeduration", "100000", "-probesize", "262144",
            "-f", "dhav", "-i", "pipe:0", "-map", "0:v:0", "-an", "-c:v", "copy", "-bsf:v", "dump_extra=freq=keyframe",
            "-mpegts_flags", "+resend_headers", "-flush_packets", "1", "-f", "mpegts", "pipe:1",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        task = asyncio.create_task(feed(reader, process.stdin))
        try:
            yield process.stdout
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
            await process.communicate()


class MediaClock:
    """Detect sustained live-edge loss from MPEG-TS video PTS, independent of camera wall time."""
    def __init__(self):
        self.last = self.best = self.behind_since = None
        self.elapsed = 0

    def observe(self, packet, now):
        start = 5 + packet[4] if packet[3] & 32 else 4
        pes = packet[start:]
        if len(pes) < 14 or not pes.startswith(bytes((0, 0, 1))) or not pes[7] & 128 or pes[8] < 5:
            return
        a,b,c,d,e = pes[9:14]
        pts = ((a & 14)<<29) | (b<<22) | ((c>>1)<<15) | (d<<7) | (e>>1)
        if self.last is not None:
            delta = ((pts - self.last + (1<<32)) % (1<<33)) - (1<<32)
            if abs(delta) > 90000 * 5:
                self.best = self.behind_since = None
            self.elapsed += delta / 90000
        self.last = pts
        offset = now - self.elapsed
        if self.best is None or offset < self.best:
            self.best = offset
        if offset - self.best < 2:
            self.behind_since = None
        elif self.behind_since is None:
            self.behind_since = now
        elif now - self.behind_since >= 1.25:
            raise CameraError("live_edge_lost")


class SharedVideo:
    """One original encoded camera stream; slow consumers cannot block it."""
    def __init__(self, service, account, camera):
        self.service, self.account, self.camera = service, account, camera
        self.queues = set()
        self.waiting = set()
        self.psi = {}
        self.bootstrap = bytearray()
        self.packet_buffer = bytearray()
        self.key_at = 0
        self.packet_at = 0
        self.idle_at = None
        self.task = asyncio.create_task(self.run())

    async def run(self):
        clock = MediaClock()
        chunks = 0
        port = None
        reopen = False
        try:
            async with self.service.engine.acquire(self.account, self.camera) as port:
                async with mpegts(port,self.camera) as reader:
                    while data := await asyncio.wait_for(reader.read(65536), XAV_STALL_TIMEOUT if chunks else XAV_START_TIMEOUT):
                        chunks += 1
                        self.packet_at = time.monotonic()
                        self.packet_buffer.extend(data)
                        output = bytearray()
                        fresh_key = False
                        while len(self.packet_buffer) >= 188:
                            packet = bytes(self.packet_buffer[:188])
                            del self.packet_buffer[:188]
                            if packet[0] != 0x47: raise CameraError('invalid_mpegts_stream')
                            pid = ((packet[1]&31)<<8)|packet[2]
                            if pid in (0,17,4096): self.psi[pid] = packet
                            random_access = ((packet[3]>>4)&2 and packet[4] and packet[5]&0x40)
                            is_key = pid == 256 and packet[1]&0x40 and random_access
                            if pid == 256 and packet[1]&0x40 and self.camera.get("transport") != "xav":
                                clock.observe(packet, self.packet_at)
                            if is_key:
                                self.bootstrap = bytearray(b''.join(self.psi.values()))
                                self.key_at = time.monotonic()
                                fresh_key = True
                            if self.bootstrap or is_key:
                                self.bootstrap.extend(packet)
                                if len(self.bootstrap)>2_000_000 or time.monotonic()-self.key_at>4:
                                    self.bootstrap.clear()
                            output.extend(packet)
                        if not output: continue
                        for queue in tuple(self.queues):
                            if queue in self.waiting and (not fresh_key or not self.bootstrap): continue
                            try:
                                queue.put_nowait(bytes(self.bootstrap) if queue in self.waiting else bytes(output))
                                self.waiting.discard(queue)
                            except asyncio.QueueFull:
                                logging.warning('xav_consumer_full subtype=%s buffered=%d',self.camera.get('preview_subtype',0),queue.bytes)
                                self.queues.discard(queue)
                                self.waiting.discard(queue)
                                while not queue.empty(): queue.get_nowait()
                                queue.put_nowait(None)
                        if self.queues:
                            self.idle_at = None
                        elif self.idle_at is None:
                            self.idle_at = time.monotonic()
                        elif time.monotonic()-self.idle_at > 8:
                            return
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logging.warning("xav_stream_retry type=%s code=%s",type(error).__name__,error.code if isinstance(error,CameraError) else 'transport')
            reopen = not (isinstance(error, CameraError) and error.code in {
                "live_edge_lost",
                "camera_certificate_changed", "device_password_rejected", "unsupported_device_auth",
            })
        else:
            reopen = bool(self.queues)
        finally:
            try:
                if reopen and port is not None:
                    await self.service.engine.invalidate(self.account, self.camera, port)
            finally:
                logging.debug('xav_source_ended subtype=%s chunks=%d consumers=%d',self.camera.get('preview_subtype',0),chunks,len(self.queues))
                for queue in tuple(self.queues):
                    while not queue.empty(): queue.get_nowait()
                    queue.put_nowait(None)
                self.queues.clear()

    async def close(self):
        self.task.cancel()
        await asyncio.gather(self.task,return_exceptions=True)


class PacketQueue(asyncio.Queue):
    def __init__(self, max_bytes=512*1024, max_age=.7):
        super().__init__(maxsize=4096)
        self.max_bytes, self.bytes = max_bytes, 0
        self.max_age = max_age

    def put_nowait(self, data):
        size = len(data) if data is not None else 0
        now = time.monotonic()
        if self.bytes+size > self.max_bytes or (data is not None and self._queue and now-self._queue[0][0] > self.max_age):
            raise asyncio.QueueFull()
        super().put_nowait((now, data))
        self.bytes += size

    def get_nowait(self):
        _, data = super().get_nowait()
        self.bytes -= len(data) if data is not None else 0
        return data

    async def read_fresh(self):
        if self._queue and time.monotonic() - self._queue[0][0] > self.max_age:
            raise CameraError("stale_consumer")
        return await super().get()


class SharedReader:
    def __init__(self, queue, initial=b""):
        self.queue, self.pending = queue, initial

    async def read(self, size):
        if not self.pending:
            self.pending = await self.queue.read_fresh()
            if self.pending is None:
                raise CameraError("p2p_unavailable")
        result, self.pending = self.pending[:size], self.pending[size:]
        return result


@asynccontextmanager
async def shared_mpegts(service, owner, camera):
    account = owner.removeprefix("web:")
    key = service.engine.key(account,camera)+":"+camera.get("tls_fingerprint","")+":"+str(camera.get('preview_subtype',0))
    stream = service.xav_streams.get(key)
    if stream is None or stream.task.done() or stream.task.cancelling():
        for cache_key, entry in tuple(service.xav_streams.items()):
            if entry.task.done(): service.xav_streams.pop(cache_key,None)
        stream = service.xav_streams[key] = SharedVideo(service,account,camera)
    queue = PacketQueue()
    stream.queues.add(queue)
    now = time.monotonic()
    initial = (bytes(stream.bootstrap)
               if now-stream.key_at < XAV_BOOTSTRAP_MAX_AGE and now-stream.packet_at < .7 else b"")
    if not initial:
        stream.waiting.add(queue)
    try:
        yield SharedReader(queue,initial)
    finally:
        stream.queues.discard(queue)
        stream.waiting.discard(queue)


async def tunnel(request, service, owner, camera_id, camera, session, control=None):
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=262144, compress=False)
    await ws.prepare(request)
    try:
        initial = bytearray()
        async with asyncio.timeout(12):
            async for message in ws:
                if message.type != aiohttp.WSMsgType.BINARY:
                    return ws
                initial.extend(message.data)
                if len(initial) > 16384:
                    return ws
                if b"\r\n\r\n" in initial:
                    break
        if not initial.startswith(b"GET /live.ts "):
            return ws
        async with shared_mpegts(service, owner, camera) as reader:
            async def outgoing():
                await ws.send_bytes(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\nConnection: close\r\nCache-Control: no-store\r\n\r\n")
                while data := await asyncio.wait_for(reader.read(65536), 15):
                    await asyncio.wait_for(ws.send_bytes(data), 1.5)

            async def incoming():
                async for _ in ws:
                    pass

            async def validate():
                while True:
                    await asyncio.sleep(service.validation_interval)
                    if await service.identity.account(session, fresh=True) != owner.removeprefix("web:"):
                        raise web.HTTPUnauthorized()
                    service.store.get(owner, camera_id)

            tasks = [asyncio.create_task(fn()) for fn in (outgoing,incoming,validate)]
            try:
                if control is not None:
                    tasks.append(asyncio.create_task(control.receive()))
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        await ws.close()
    return ws
