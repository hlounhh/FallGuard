"""Account-authenticated reverse relay for the native GPU worker."""
import asyncio
import hmac
import re
import uuid

import aiohttp
from aiohttp import web


def allowed(method, path, websocket=False):
    if websocket:
        return method == "GET" and path in ("/ws", "/rtsp")
    if path in ("/status", "/source", "/ai-settings", "/frame.jpg", "/snapshot.jpg"):
        return method == "GET"
    if path == "/video-jobs/claim": return method == "POST"
    return bool(re.fullmatch(r"/video-jobs/[A-Za-z0-9_-]{1,160}/(source|progress|result|complete|failed)",path)) and method in ("GET","POST","PUT")


class NativeRelays:
    def __init__(self, service):
        self.service = service
        self.agents = {}
        self.pending = {}
        self.active = {}

    async def agent(self, request, account):
        socket = web.WebSocketResponse(heartbeat=15,max_msg_size=16384,compress=False)
        await socket.prepare(request)
        entry = None
        try:
            first = await socket.receive_json(timeout=8)
            token = first.get("token","")
            if not isinstance(token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}",token):
                return socket
            old = self.agents.get(account)
            entry = {"socket":socket,"token":token,"channels":set()}
            self.agents[account] = entry
            if old:
                await old["socket"].close(code=4001,message=b"Replaced")
            await socket.send_json({"ready":True})

                                                                           
            try:
                from .auth import bearer
            except ImportError:
                from auth import bearer
            session = bearer(request)
            entry["session"] = session
            async def revalidate():
                while True:
                    await asyncio.sleep(self.service.validation_interval)
                    if await self.service.identity.account(session,fresh=True) != account:
                        break
            async def receive():
                async for _ in socket: pass
            tasks = [asyncio.create_task(fn()) for fn in (revalidate,receive)]
            try:
                done,_ = await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
                for task in done: task.result()
            finally:
                for task in tasks: task.cancel()
                await asyncio.gather(*tasks,return_exceptions=True)
        finally:
            if entry:
                await asyncio.gather(*(channel.close(code=1008,message=b'Relay closed') for channel in tuple(entry['channels'])),return_exceptions=True)
            if self.agents.get(account) is entry:
                self.agents.pop(account,None)
                for owner,future in tuple(self.pending.values()):
                    if owner == account and not future.done(): future.cancel()
            await socket.close()
        return socket

    async def channel(self, request, account):
        entry = self.pending.get(request.match_info['id'])
        if not entry or entry[0] != account or entry[1].done(): raise web.HTTPNotFound()
        socket = web.WebSocketResponse(heartbeat=15,max_msg_size=2*1024*1024,compress=False)
        await socket.prepare(request)
        finished = asyncio.Event()
        entry[1].set_result((socket,finished))
        try:
            await finished.wait()
        finally:
            await socket.close()
        return socket

    async def forward(self, request):
        account = request.match_info['owner']
        entry = self.agents.get(account)
        token = request.query.get('token','')
        if (not entry or not token or not hmac.compare_digest(token,entry['token'])):
            raise web.HTTPForbidden()
        path = '/'+request.match_info['tail']
        websocket = request.headers.get('Upgrade','').lower() == 'websocket'
        if not allowed(request.method,path,websocket): raise web.HTTPNotFound()
        if self.active.get(account,0) >= 12: raise web.HTTPTooManyRequests()
        self.active[account] = self.active.get(account,0)+1
        identifier = str(uuid.uuid4())
        future = asyncio.get_running_loop().create_future()
        self.pending[identifier] = (account,future)
        channel = finished = None
        try:
            direct = False
            camera_id = request.query.get("camera", "").removeprefix("bridge-")
            if path == "/rtsp" and request.query.get("camera") == "bridge-" + camera_id and re.fullmatch(r"[a-f0-9-]{36}", camera_id):
                try:
                    from .app import native_camera, stream_camera
                except ImportError:
                    from app import native_camera, stream_camera
                _, device = native_camera(self.service.store, account, camera_id)
                direct = device.get("transport") != "xav"
            await entry['socket'].send_json({'direct':direct,'id':identifier,'path':path,'method':request.method,
                'query':dict(request.query),'websocket':websocket,'content_type':request.content_type})
            channel,finished = await asyncio.wait_for(future,12)
            entry['channels'].add(channel)
            if not websocket:
                async for data in request.content.iter_chunked(65536): await channel.send_bytes(data)
                await channel.send_json({'end_request':True})
            first = await channel.receive_json(timeout=15)
            if websocket:
                if first.get('status') != 101: raise web.HTTPBadGateway()
                if direct and first.get("direct") is True:
                    if entry is not self.agents.get(account):
                        raise web.HTTPForbidden()
                    return await stream_camera(request,account,camera_id,entry["session"],channel)
                socket = web.WebSocketResponse(heartbeat=20,max_msg_size=2*1024*1024,compress=False)
                await socket.prepare(request)
                async def copy(source,target):
                    async for message in source:
                        if message.type == aiohttp.WSMsgType.BINARY: await target.send_bytes(message.data)
                        elif message.type == aiohttp.WSMsgType.TEXT: await target.send_str(message.data)
                tasks = [asyncio.create_task(copy(socket,channel)),asyncio.create_task(copy(channel,socket))]
                try:
                    done,_ = await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
                    for task in done: task.result()
                finally:
                    for task in tasks: task.cancel()
                    await asyncio.gather(*tasks,return_exceptions=True)
                    await socket.close()
                return socket
            status = first.get('status',502)
            if not isinstance(status,int) or not 200 <= status <= 599: raise web.HTTPBadGateway()
            response = web.StreamResponse(status=status,headers={'Content-Type':first.get('content_type','application/octet-stream'),'Cache-Control':'no-store'})
            await response.prepare(request)
            async for message in channel:
                if message.type == aiohttp.WSMsgType.BINARY: await response.write(message.data)
                elif message.type == aiohttp.WSMsgType.TEXT and message.json().get('end_response'): break
            await response.write_eof()
            return response
        finally:
            self.pending.pop(identifier,None)
            if finished: finished.set()
            if channel: await channel.close()
            if channel: entry['channels'].discard(channel)
            self.active[account] -= 1

    async def close(self):
        await asyncio.gather(*(entry['socket'].close() for entry in tuple(self.agents.values())),return_exceptions=True)
