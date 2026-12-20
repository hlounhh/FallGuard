"""Outbound-only native relay. Credentials are supplied through the environment."""
import asyncio
import json
import os
from pathlib import Path
import ssl
import sys

import aiohttp

from bridge.native_relay import allowed


async def channel(client, bridge, local, headers, command):
    path = command.get('path','')
    method = command.get('method','')
    websocket = command.get('websocket') is True
    if not allowed(method,path,websocket): return
    url = bridge.replace('https://','wss://',1)+'/v1/native-channels/'+command['id']
    async with client.ws_connect(url,headers=headers,heartbeat=15,max_msg_size=2*1024*1024,compress=0) as remote:
        if websocket and path == "/rtsp" and command.get("direct") is True:
            query = command["query"]
            async def enabled():
                async with client.get(local+"/status", params={"token":query["token"]},
                                      timeout=3, allow_redirects=False) as response:
                    state = await response.json()
                    return state.get("enabled") is True and any(
                        row.get("camera") == query.get("camera") for row in state.get("cameras", []))
            if not await enabled():
                await remote.send_json({"status":403})
                return
            await remote.send_json({"status":101,"direct":True})
            while not remote.closed:
                try:
                    await remote.receive(timeout=1)
                    return
                except asyncio.TimeoutError:
                    if not await enabled():
                        return
            return
        if websocket:
            async with client.ws_connect(local+path,params=command['query'],heartbeat=15,max_msg_size=2*1024*1024,compress=0) as source:
                await remote.send_json({'status':101})
                async def copy(reader,writer):
                    feedback = False
                    receipt = None
                    async for message in reader:
                        if message.type == aiohttp.WSMsgType.BINARY:
                            await writer.send_bytes(message.data)
                            if receipt is not None:
                                await remote.send_json({"type":"preview-ack","receipt":receipt})
                                receipt = None
                        elif message.type == aiohttp.WSMsgType.TEXT:
                            await writer.send_str(message.data)
                            if reader is remote and path == "/ws":
                                payload = message.json()
                                if payload.get("type") == "hello" and payload.get("preview_ack"):
                                    feedback = True
                                    await remote.send_json({"type":"preview-ack","receipt":0})
                                if feedback and payload.get("type") == "preview":
                                    receipt = payload.get("receipt")
                tasks = [asyncio.create_task(copy(source,remote)),asyncio.create_task(copy(remote,source))]
                try:
                    done,_ = await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
                    for task in done: task.result()
                finally:
                    for task in tasks: task.cancel()
                    await asyncio.gather(*tasks,return_exceptions=True)
            return
        async def body():
            async for message in remote:
                if message.type == aiohttp.WSMsgType.BINARY: yield message.data
                elif message.type == aiohttp.WSMsgType.TEXT and message.json().get('end_request'): break
                                                                               
        if method == 'GET':
            async for part in body():
                if part: raise ValueError('Unexpected GET body')
            payload = None
        else:
            payload = body()
        async with client.request(method,local+path,params=command['query'],data=payload,
                headers={'Content-Type':command.get('content_type','application/octet-stream')},allow_redirects=False) as source:
            await remote.send_json({'status':source.status,'content_type':source.headers.get('Content-Type','application/octet-stream')})
            async for part in source.content.iter_chunked(65536): await remote.send_bytes(part)
            await remote.send_json({'end_response':True})


async def run(bridge, port, state):
    context = ssl.create_default_context(cafile=str(Path(__file__).resolve().parents[1]/'bridge/bridge-ca.pem'))
    headers = {'Authorization':'Bearer '+os.environ['FG_NATIVE_SESSION']}
    local = f'http://127.0.0.1:{port}'
    tasks = set()
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=context),
            timeout=aiohttp.ClientTimeout(total=None,connect=12)) as client:
        while True:
            replaced = False
            try:
                url = bridge.replace('https://','wss://',1)+'/v1/native-agent'
                async with client.ws_connect(url,headers=headers,heartbeat=15,max_msg_size=16384) as socket:
                    await socket.send_json({'token':os.environ['FG_NATIVE_RELAY_TOKEN']})
                    if not (await socket.receive_json(timeout=10)).get('ready'): raise RuntimeError('Agent unavailable')
                    state.write_text(json.dumps({'pid':os.getpid(),'port':port,'ready':True,'bridge':bridge}))
                    async for message in socket:
                        if message.type == aiohttp.WSMsgType.TEXT:
                            command = message.json()
                            if not isinstance(command.get('id'),str): continue
                            if len(tasks)>=12: continue
                            task = asyncio.create_task(channel(client,bridge,local,headers,command))
                            tasks.add(task)
                            def done(task):
                                tasks.discard(task)
                                if not task.cancelled(): task.exception()
                            task.add_done_callback(done)
                    replaced = socket.close_code == 4001
            except (aiohttp.ClientError,OSError,TimeoutError,RuntimeError) as error:
                print('Native relay retry: '+type(error).__name__,flush=True)
            finally:
                for task in tuple(tasks): task.cancel()
                await asyncio.gather(*tuple(tasks),return_exceptions=True)
                tasks.clear()
            if replaced: return
            await asyncio.sleep(3)


if __name__ == '__main__':
    asyncio.run(run(sys.argv[1].rstrip('/'),int(sys.argv[2]),Path(sys.argv[3])))
