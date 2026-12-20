"""Authenticated byte transport. The PC forwards encoded RTSP without decoding."""
import asyncio
from contextlib import suppress
from urllib.parse import urlsplit, unquote
from ipaddress import ip_address

import aiohttp
from aiohttp import web


class SourceTransport:
    def __init__(self, rust, token, inventory, enabled):
        self.rust, self.token = rust, token
        self.inventory, self.enabled = inventory, enabled
        self.session = None
        self.streams = {}

    async def start(self, app):
        self.session = aiohttp.ClientSession(headers={'X-FallGuard-Relay': self.token},
                                             timeout=aiohttp.ClientTimeout(total=110))
        yield
        await self.session.close()

    async def resolve(self, request):
        if request.query.get('token') != self.token:
            raise web.HTTPForbidden()
        camera = request.query.get('camera', '')
        if not self.enabled() or camera not in self.inventory():
            raise web.HTTPNotFound()
        async with self.session.get(self.rust + '/api/gpu-source/' + camera) as response:
            if response.status != 200:
                raise web.HTTPServiceUnavailable()
            value = await response.json()
        parsed = urlsplit(value['url'])
        if parsed.scheme not in ('rtsp', 'http') or not parsed.hostname:
            raise web.HTTPServiceUnavailable()
        if parsed.scheme == 'http':
                                                                          
                                                                         
            try:
                local = ip_address(parsed.hostname).is_loopback
            except ValueError:
                local = False
            if (not camera.startswith('bridge-') or not local or not parsed.port
                    or parsed.username or parsed.password or parsed.path != '/live.ts' or parsed.query):
                raise web.HTTPServiceUnavailable()
        return camera, parsed

    async def describe(self, request):
        _, parsed = await self.resolve(request)
        return web.json_response({'protocol': parsed.scheme, 'username': unquote(parsed.username or ''),
                                  'password': unquote(parsed.password or ''),
                                  'path': parsed.path + ('?' + parsed.query if parsed.query else '')},
                                 headers={'Cache-Control': 'no-store'})

    async def tunnel(self, request):
        camera, parsed = await self.resolve(request)
        if self.streams.get(camera, 0) >= 1:
            raise web.HTTPTooManyRequests()
        self.streams[camera] = self.streams.get(camera, 0) + 1
        writer = None
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(parsed.hostname, parsed.port or (554 if parsed.scheme == 'rtsp' else 80)), 10)
            ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1024*1024)
            await ws.prepare(request)

            async def upstream():
                async for message in ws:
                    if message.type == aiohttp.WSMsgType.BINARY:
                        writer.write(message.data)
                        await writer.drain()

            async def downstream():
                while data := await reader.read(65536):
                    await ws.send_bytes(data)

            async def watch():
                while self.enabled() and camera in self.inventory():
                    await asyncio.sleep(.25)

            tasks = [asyncio.create_task(fn()) for fn in (upstream, downstream, watch)]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await ws.close()
            return ws
        finally:
            self.streams[camera] -= 1
            if writer:
                writer.close()
                with suppress(OSError):
                    await writer.wait_closed()
