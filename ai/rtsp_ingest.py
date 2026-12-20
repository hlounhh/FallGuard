"""GPU-side decode of the camera's original encoded stream over authenticated WS."""
import asyncio
from contextlib import suppress
import os
import logging
import time
from urllib.parse import quote

import aiohttp
import cv2

OPEN_LOCK = asyncio.Lock()
LOW_LATENCY = 'rtsp_transport;tcp|flags;low_delay|max_delay;0|reorder_queue_size;0|probesize;2097152|analyzeduration;100000'


def decoder_url(source, port):
    path = source['path']
    protocol = source.get('protocol', 'rtsp')
    if not path.startswith('/') or '\r' in path or '\n' in path or protocol not in ('rtsp', 'http'):
        raise ValueError('Invalid camera source')
    if protocol == 'http':
        if path != '/live.ts':
            raise ValueError('Invalid Bridge stream path')
        return f'http://127.0.0.1:{port}{path}'
    return f"rtsp://{quote(source['username'], safe='')}:{quote(source['password'], safe='')}@127.0.0.1:{port}{path}"


async def ingest(worker, session, relay, token):
    logging.getLogger('fallguard.source').info('Camera %s source reader ready',worker.host)
    retry_delay = .25
    while True:
        if not worker.enabled:
            await asyncio.sleep(.2)
            continue
        try:
            await capture(worker, session, relay, token)
            retry_delay = .25
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logging.getLogger('fallguard.source').warning('Camera %s source retry: %s',worker.host,type(error).__name__)
            await asyncio.sleep(retry_delay)
            retry_delay = min(2., retry_delay*2)


async def capture(worker, session, relay, token):
    logging.getLogger('fallguard.source').info('Camera %s opening source',worker.host)
    params = {'token': token, 'camera': worker.host}
    async with session.get(relay + '/source', params=params) as response:
        response.raise_for_status()
        source = await response.json()
    logging.getLogger('fallguard.source').info('Camera %s source resolved',worker.host)
    decoder_url(source, 1)
    tasks = set()

    async def accept(reader, writer):
        task = asyncio.current_task()
        tasks.add(task)
        try:
            url = relay.replace('https://', 'wss://').replace('http://', 'ws://') + '/rtsp'
            async with session.ws_connect(url, params=params, heartbeat=20, max_msg_size=1024*1024) as ws:
                async def send():
                    while data := await reader.read(65536):
                        await ws.send_bytes(data)

                async def receive():
                    async for message in ws:
                        if message.type == aiohttp.WSMsgType.BINARY:
                            writer.write(message.data)
                            await writer.drain()
                pair = [asyncio.create_task(send()), asyncio.create_task(receive())]
                try:
                    await asyncio.wait(pair, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for item in pair:
                        item.cancel()
                    await asyncio.gather(*pair, return_exceptions=True)
        except (aiohttp.ClientError, OSError, TimeoutError):
            pass
        finally:
            tasks.discard(task)
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    server = await asyncio.start_server(accept, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    url = decoder_url(source, port)
    cap = None
    generation = worker.generation
    try:
        async with OPEN_LOCK:
            previous = os.environ.get('OPENCV_FFMPEG_CAPTURE_OPTIONS')
            os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS'] = (LOW_LATENCY if source.get('protocol', 'rtsp') == 'rtsp'
                else 'fflags;nobuffer|flags;low_delay|max_delay;0|probesize;262144|analyzeduration;100000')
            try:
                opening = asyncio.create_task(asyncio.to_thread(cv2.VideoCapture, url, cv2.CAP_FFMPEG,
                    [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 15000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000,
                     cv2.CAP_PROP_N_THREADS, 2]))
                try:
                    cap = await asyncio.shield(opening)
                except asyncio.CancelledError:
                    cap = await opening
                    raise
            finally:
                if previous is None: os.environ.pop('OPENCV_FFMPEG_CAPTURE_OPTIONS',None)
                else: os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS']=previous
        if not cap.isOpened():
            raise RuntimeError('Source unavailable')
        logging.getLogger('fallguard.source').info('Camera %s decoder opened %dx%d at %.1f FPS',
            worker.host,cap.get(cv2.CAP_PROP_FRAME_WIDTH),cap.get(cv2.CAP_PROP_FRAME_HEIGHT),cap.get(cv2.CAP_PROP_FPS))
        while worker.enabled and worker.generation == generation:
            reading = asyncio.create_task(asyncio.to_thread(cap.read))
            try:
                ok, frame = await asyncio.shield(reading)
            except asyncio.CancelledError:
                await reading
                raise
            if not ok:
                break
            now = time.monotonic()
            worker.source_shape = frame.shape[:2]
            worker.source_seq += 1
            worker.latest_source = (frame, generation, worker.source_seq, now)
            if worker.preview_frames.full():
                worker.preview_frames.get_nowait()
            worker.preview_frames.put_nowait(worker.latest_source)
            if worker.pending.full():
                worker.pending.get_nowait()
            worker.pending.put_nowait((frame, {'generation': generation}, now))
    finally:
        if cap is not None:
            await asyncio.to_thread(cap.release)
        server.close()
        await server.wait_closed()
        closing = tuple(tasks)
        for task in closing:
            task.cancel()
        await asyncio.gather(*closing, return_exceptions=True)
