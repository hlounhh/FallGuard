"""Copy the main RTSP video into short MP4 fragments for browser decoding."""
import asyncio
from contextlib import suppress
import logging
import struct
import time
import uuid
from urllib.parse import quote

import imageio_ffmpeg


async def fragmented_mp4(reader):
    initialization = b""
    fragment = b""
    while True:
        header = await reader.readexactly(8)
        size, kind = struct.unpack(">I4s", header)
        if not 8 <= size <= 550_000:
            raise ValueError("Unexpected MP4 box size")
        box = header + await reader.readexactly(size - 8)
        if kind in (b"ftyp", b"moov"):
            initialization += box
            if kind == b"moov":
                yield mime_type(box), initialization
                initialization = b""
        elif kind == b"moof":
            fragment = box
        elif kind == b"mdat" and fragment:
            if len(fragment) + size > 550_000:
                raise ValueError("MP4 fragment too large")
            yield None, fragment + box
            fragment = b""


def mime_type(moov):
    avc = moov.find(b"avcC")
    if avc >= 0 and moov[avc + 4:avc + 5] == b"\x01" and avc + 8 <= len(moov):
        return f'video/mp4; codecs="avc1.{moov[avc + 5:avc + 8].hex()}"'
    hevc = moov.find(b"hvcC")
    config = moov[hevc + 4:hevc + 17]
    if hevc >= 0 and len(config) == 13 and config[0] == 1:
        profile = config[1]
        space = ("", "A", "B", "C")[profile >> 6]
        compatibility = int(f"{int.from_bytes(config[2:6], 'big'):032b}"[::-1], 2)
        tier = "H" if profile & 32 else "L"
        constraints = "".join(f".{byte:02X}" for byte in config[6:12].rstrip(b"\x00"))
        tag = "hvc1" if b"hvc1" in moov else "hev1"
        return f'video/mp4; codecs="{tag}.{space}{profile & 31}.{compatibility:X}.{tier}{config[12]}{constraints}"'
    raise ValueError("Unsupported camera codec")


def mp4_output():
    return ["-map", "0:v:0", "-an", "-c:v", "copy",
            "-movflags", "+empty_moov+default_base_moof+frag_keyframe",
            "-frag_duration", "100000", "-flush_packets", "1", "-f", "mp4", "pipe:1"]


def key_fragment(part):
    moof_size = int.from_bytes(part[:4], "big")
    pos = part.find(b"trun", 8, moof_size)
    if pos < 0:
        return False
    flags = int.from_bytes(part[pos + 5:pos + 8], "big")
    sample = pos + 12 + (4 if flags & 1 else 0)
    if not flags & 4:
        if flags & 0x400:
            sample += 4 * (bool(flags & 0x100) + bool(flags & 0x200))
        else:
            pos = part.find(b"tfhd", 8, moof_size)
            if pos < 0:
                return False
            defaults = int.from_bytes(part[pos + 5:pos + 8], "big")
            if not defaults & 0x20:
                return False
            sample = pos + 12 + (8 if defaults & 1 else 0)
            sample += 4 * (bool(defaults & 2) + bool(defaults & 8) + bool(defaults & 16))
    return sample + 4 <= moof_size and not int.from_bytes(part[sample:sample + 4], "big") & 0x10000


class WarmMp4:
    """Share one camera source, with separately validated subscriptions."""
    def __init__(self, socket, analysis, produce, *, shared=False):
        self.socket = socket
        self.analysis = analysis
        self.group = str(uuid.uuid4()) if shared else None
        self.jpeg = set()
        self.monitors = set()
        self.active = set()
        self.waiting = set()
        self.lock = asyncio.Lock()
        self.mime = None
        self.init = None
        self.gop = []
        self.gop_size = 0
        self.key_at = 0
        self.latest_at = 0
        self.latest_stamp = 0
        self.idle = None
        self.task = asyncio.create_task(produce(self))

    def __contains__(self, _):
        return bool(self.jpeg or self.monitors or self.active.intersection(self.analysis))

    def subscribed(self, request_id):
        return request_id in self.active and request_id not in self.jpeg and request_id not in self.monitors

    async def send_json(self, data):
        self.mime = data["mime"]

    async def _start(self, request_id):
        await self.socket.send_json({"type":"mp4-format","id":request_id,"mime":self.mime})
        await self._send_part(request_id,self.init)

    async def _send_part(self, request_id, part, stamp=None):
        at = stamp if stamp is not None else time.time_ns() // 1_000_000
        await self.socket.send_bytes(request_id.encode("ascii") + b"FGM2" + struct.pack(">d",at) + part[4:])

    async def _replay(self, request_id):
        if not self.subscribed(request_id):
            return
        now = time.monotonic()
        if not self.init:
            return
        if not self.gop or now - self.key_at > .9 or now - self.latest_at > .5:
            self.waiting.add(request_id)
            return
        self.waiting.discard(request_id)
        await self._start(request_id)
        batch = bytearray(b"FGM1")
        for part in self.gop:
            if len(batch) + len(part) > 550_000:
                await self._send_part(request_id,batch,self.latest_stamp)
                batch = bytearray(b"FGM1")
            batch.extend(part[4:])
        if len(batch) > 4:
            await self._send_part(request_id,batch,self.latest_stamp)

    async def resync(self, request_id):
        async with self.lock:
            if request_id in self.active:
                await self._replay(request_id)

    async def reset_media(self):
        async with self.lock:
            for request_id in self.active:
                if self.subscribed(request_id):
                    await self.socket.send_json({"type":"mp4-reset","id":request_id})
            self.mime = self.init = None
            self.gop.clear()
            self.gop_size = 0
            self.key_at = self.latest_at = self.latest_stamp = 0
            self.waiting.clear()

    async def send_bytes(self, packet):
        body = packet[36:]
        stamp = time.time_ns() // 1_000_000
        async with self.lock:
            if body[:4] == b"FGT1":
                if self.group:
                    await self.socket.send_bytes(self.group.encode("ascii") + body)
                    return
                for request_id in self.active - self.waiting:
                    if request_id in self.analysis:
                        await self.socket.send_bytes(request_id.encode("ascii") + body)
                return
            if self.init is None:
                self.init = body
                for request_id in tuple(self.active):
                    if self.subscribed(request_id):
                        await self._start(request_id)
                return
            self.latest_at = time.monotonic()
            self.latest_stamp = stamp
            if key_fragment(body[4:]):
                self.gop = [body]
                self.gop_size = len(body)
                self.key_at = time.monotonic()
                for request_id in tuple(self.waiting):
                    await self._start(request_id)
                self.waiting.clear()
            elif self.gop:
                self.gop_size += len(body)
                if self.gop_size <= 2_000_000 and self.latest_at - self.key_at <= 4:
                    self.gop.append(body)
                else:
                    self.gop.clear()
            receiving = self.active - self.waiting - self.jpeg - self.monitors
            if self.group:
                if receiving:
                    await self._send_part(self.group,body,stamp)
            else:
                for request_id in receiving:
                    await self._send_part(request_id,body,stamp)

    async def attach(self, request_id, validate, interval, *, jpeg=False, monitor=False):
        async def revalidate():
            while True:
                await asyncio.sleep(interval)
                await asyncio.wait_for(validate(), timeout=3)

        checking = asyncio.create_task(revalidate())
        try:
            async with self.lock:
                if self.idle is not None:
                    self.idle.cancel()
                    self.idle = None
                self.active.add(request_id)
                if jpeg:
                    self.jpeg.add(request_id)
                if monitor:
                    self.monitors.add(request_id)
                if self.group:
                    await self.socket.send_json({"type":"source-group","id":request_id,"group":self.group})
                await self._replay(request_id)
            done, _ = await asyncio.wait((checking,self.task),return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            self.active.discard(request_id)
            self.jpeg.discard(request_id)
            self.monitors.discard(request_id)
            self.waiting.discard(request_id)
            checking.cancel()
            await asyncio.gather(checking,return_exceptions=True)
            if not self.active and not self.task.done():
                self.idle = asyncio.get_running_loop().call_later(30,self.task.cancel)


async def preview_mp4(socket, prefix, camera, port, frames, analysis, on_stable, source=None):
    password = quote(camera["password"], safe="")
    uri = f"rtsp://admin:{password}@127.0.0.1:{port}/cam/realmonitor?channel=1&subtype=0"
    input_args = (
        imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "error",
        "-rtsp_transport", "tcp", "-timeout", "8000000", "-max_delay", "0",
        "-reorder_queue_size", "0", "-analyzeduration", "150000", "-probesize", "262144",
        "-threads", "2", "-i", uri,
    )
    if source is not None:
        input_args = (imageio_ffmpeg.get_ffmpeg_exe(), "-loglevel", "error",
                      "-analyzeduration", "100000", "-probesize", "262144", "-f", "mpegts", "-i", "pipe:0")
    process = await asyncio.create_subprocess_exec(
        *input_args, *mp4_output(), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        stdin=asyncio.subprocess.PIPE if source is not None else asyncio.subprocess.DEVNULL,
    )
    async def pump():
        try:
            while data := await source.read(65536):
                process.stdin.write(data)
                await asyncio.wait_for(process.stdin.drain(), .8)
        finally:
            process.stdin.close()
    feeder = asyncio.create_task(pump()) if source is not None else None
    request_id = prefix.decode("ascii")
    latest_jpeg = None
    jpeg_ready = asyncio.Event()

    init = None
    samples = None
    retiring_sampler = None
    queue = None

    async def sample(inbox):
        nonlocal latest_jpeg
        decoder = await asyncio.create_subprocess_exec(
            imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "error",
            "-analyzeduration", "100000", "-probesize", "131072", "-threads", "1",
            "-f", "mp4", "-i", "pipe:0", "-map", "0:v:0", "-an", "-filter_threads", "1",
            "-vf", "fps=8,scale='min(640,iw)':-2", "-threads", "1", "-c:v", "mjpeg",
            "-q:v", "6", "-flush_packets", "1", "-f", "image2pipe", "pipe:1",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )

        async def feed():
            while True:
                decoder.stdin.write(await inbox.get())
                await asyncio.wait_for(decoder.stdin.drain(), .8)

        async def read():
            nonlocal latest_jpeg
            async for jpeg in frames(decoder.stdout):
                latest_jpeg = (time.time_ns() // 1_000_000, jpeg)
                jpeg_ready.set()

        tasks = [asyncio.create_task(fn()) for fn in (feed, read)]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if decoder.returncode is None:
                with suppress(ProcessLookupError):
                    decoder.kill()
            await decoder.communicate()

    async def publish_samples():
        nonlocal latest_jpeg
        while True:
            await jpeg_ready.wait()
            jpeg_ready.clear()
            current, latest_jpeg = latest_jpeg, None
            if current is None or request_id not in analysis:
                continue
            captured, jpeg = current
            if time.time_ns() // 1_000_000 - captured < 250:
                try:
                    await asyncio.wait_for(
                        socket.send_bytes(prefix + b"FGT1" + struct.pack(">d", captured) + jpeg), timeout=.5
                    )
                except (TimeoutError, OSError):
                    pass

    stream = fragmented_mp4(process.stdout)
    publisher = asyncio.create_task(publish_samples())
    sent = 0
    try:
        while True:
            mime, part = await asyncio.wait_for(anext(stream), timeout=2.8 if sent else 8)
            if mime:
                await socket.send_json({"type":"mp4-format", "id":request_id, "mime":mime})
            await asyncio.wait_for(socket.send_bytes(prefix + b"FGM1" + part), timeout=2)
            enabled = request_id in analysis
            if samples and (samples.done() or not enabled or queue.full() or mime):
                samples.cancel()
                retiring_sampler = samples
                samples = queue = latest_jpeg = None
            if retiring_sampler and retiring_sampler.done():
                if not retiring_sampler.cancelled():
                    retiring_sampler.exception()
                retiring_sampler = None
            if mime:
                init = part
            else:
                                                                       
                if enabled and not samples and not retiring_sampler and init and key_fragment(part):
                    queue = asyncio.Queue(maxsize=5)
                    queue.put_nowait(init)
                    samples = asyncio.create_task(sample(queue))
                if samples:
                    queue.put_nowait(part)
                sent += 1
                if sent == 12:
                    on_stable()
    except (asyncio.IncompleteReadError, StopAsyncIteration, TimeoutError, ValueError) as error:
        logging.warning("web_mp4 source ended type=%s fragments=%d", type(error).__name__, sent)
    finally:
        await stream.aclose()
        publisher.cancel()
        if feeder:
            feeder.cancel()
            await asyncio.gather(feeder, return_exceptions=True)
        if samples:
            samples.cancel()
        await asyncio.gather(*(task for task in (publisher, samples, retiring_sampler) if task), return_exceptions=True)
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
        await process.communicate()
