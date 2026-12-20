"""Leased GPU file jobs producing seekable H.264 MP4, using the live pose model."""
import asyncio
import ssl
import os
import logging
from pathlib import Path
import shutil
import subprocess
import time

import aiohttp
import cv2
from ai.rtsp_ingest import OPEN_LOCK
from ai.pose_overlay import draw_pose_overlay

log = logging.getLogger('fallguard.video')


async def run_video_jobs(model, model_lock, gpu, worker_type, relay, token):
    root = Path(__file__).resolve().parents[1]/'video-jobs'
    root.mkdir(exist_ok=True)
    context = ssl.create_default_context(cafile=os.environ.get('FG_RELAY_CA_FILE'))
    if os.environ.get('FG_RELAY_CA_FILE'):
        context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=context),timeout=aiohttp.ClientTimeout(total=1800,connect=15)) as session:
        while True:
            job = None
            try:
                async with session.post(relay+'/video-jobs/claim',params={'token':token}) as response:
                    response.raise_for_status()
                    job = await response.json()
                if job:
                    await process_job(job,model,model_lock,gpu,worker_type,relay,token,session,root)
                else:
                    await asyncio.sleep(2)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log.warning('Video job %s: %s',job['id'] if job else '-',type(error).__name__)
                if job:
                    try:
                        async with session.post(relay+f"/video-jobs/{job['id']}/failed",params={'token':token},
                            json={'lease':job['lease'],'error':type(error).__name__}) as response:
                            await response.read()
                    except (aiohttp.ClientError,asyncio.TimeoutError):
                        pass
                await asyncio.sleep(3)


async def process_job(job,model,model_lock,gpu,worker_type,relay,token,session,root):
    directory = root/(job['id']+'-'+job['lease'])
    directory.mkdir(exist_ok=True)
    source, output = directory/'source.video', directory/'result.mp4'
    base = relay+f"/video-jobs/{job['id']}"
    params = {'token':token,'lease':job['lease']}
    latest = (0.,0)

    def progress(value, frames):
        nonlocal latest
        latest = (max(value, latest[0]), frames)

    async def report_progress():
        last_ack = time.monotonic()
        while True:
            value, frames = latest
            try:
                async with session.post(base+'/progress',params=params,timeout=10,
                    json={'lease':job['lease'],'progress':value,'frames':frames}) as response:
                    response.raise_for_status()
                    await response.read()
                last_ack = time.monotonic()
            except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                if (isinstance(error,aiohttp.ClientResponseError) and error.status < 500 and error.status != 429
                    or time.monotonic() - last_ack >= 60):
                    raise
            await asyncio.sleep(1)

    processing = asyncio.create_task(process_video_file(
        job,model,model_lock,gpu,worker_type,session,base,params,source,output,progress))
    reporter = asyncio.create_task(report_progress())
    try:
        try:
            done, _ = await asyncio.wait((processing,reporter),return_when=asyncio.FIRST_COMPLETED)
            if reporter in done:
                await reporter
            report = await processing
        finally:
            for task in (processing,reporter):
                if not task.done():
                    task.cancel()
            await asyncio.gather(processing,reporter,return_exceptions=True)
        async with session.post(base+'/complete',params=params,json={'lease':job['lease'],'report':report}) as response:
            response.raise_for_status()
            await response.read()
        log.info('Video %s ready: %d frames, %d falls',job['id'],report['frames'],len(report['falls']))
    finally:
        if directory.resolve().parent == root.resolve():
            shutil.rmtree(directory)


async def process_video_file(job,model,model_lock,gpu,worker_type,session,base,params,source,output,progress):
    encoder = None
    cap = None
    try:
        source_size = job.get('byte_count',0)
        downloaded = 0
        async with session.get(base+'/source',params=params) as response:
            response.raise_for_status()
            source_size = source_size or response.content_length or 0
            with source.open('wb') as file:
                async for chunk in response.content.iter_chunked(1024*1024):
                    file.write(chunk)
                    downloaded += len(chunk)
                    if source_size:
                        progress(.20*min(1,downloaded/source_size),0)
        if source_size and downloaded != source_size:
            raise IOError('Incomplete video transfer')
        progress(.20,0)
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            raise RuntimeError('FFmpeg is required for browser video playback')
        async with OPEN_LOCK:
            cap = cv2.VideoCapture(str(source))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.
        total = max(0,int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
        worker = worker_type('video-'+job['id'],model,model_lock,gpu)
        if 'settings' in job:
            worker.apply_settings(job['settings'])
        falls, frames = [], 0
        with (source.parent/'encoder.log').open('wb') as encoder_log:
            while True:
                reading = asyncio.create_task(asyncio.to_thread(cap.read))
                try:
                    ok, image = await asyncio.shield(reading)
                except asyncio.CancelledError:
                    await reading
                    raise
                if not ok:
                    break
                h,w = image.shape[:2]
                width = min(960,w)//2*2
                height = max(2,round(h*width/w)//2*2)
                async with model_lock:
                    task = asyncio.create_task(asyncio.to_thread(worker.infer_frame,image,frames/fps,False))
                    try:
                        _,_,_,events = await asyncio.shield(task)
                    except asyncio.CancelledError:
                        await task
                        raise
                    tracks = worker.analysis_history[-1][1]
                    settings = dict(worker.settings)
                for event in events:
                    if event['state']=='DA NGA':
                        falls.append(event['timestamp'])
                image = await asyncio.to_thread(draw_pose_overlay,image,tracks,settings)
                if (w,h) != (width,height):
                    image = cv2.resize(image,(width,height))
                if encoder is None:
                    encoder = subprocess.Popen([ffmpeg,'-hide_banner','-loglevel','error','-y',
                        '-f','rawvideo','-pix_fmt','bgr24','-s',f'{width}x{height}','-r',str(fps),'-i','pipe:0',
                        '-i',str(source),'-map','0:v:0','-map','1:a?',
                        '-c:v','libx264','-threads','2','-preset','veryfast','-crf','22','-pix_fmt','yuv420p',
                        '-c:a','aac','-movflags','+faststart','-shortest',str(output)],
                        stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=encoder_log)
                await asyncio.to_thread(encoder.stdin.write,image.tobytes())
                frames += 1
                progress(.20+.75*frames/max(total,frames+1),frames)
                await asyncio.sleep(0)
            if not encoder or frames==0:
                raise ValueError('No video frames')
            encoder.stdin.close()
            code = await asyncio.to_thread(encoder.wait)
            if code != 0:
                raise RuntimeError('Video encoding failed')
        progress(.95,frames)
        size = output.stat().st_size

        async def result_chunks():
            sent = 0
            with output.open('rb') as file:
                while chunk := await asyncio.to_thread(file.read,256*1024):
                    yield chunk
                    sent += len(chunk)
                    progress(.95+.04*sent/size,frames)

        async with session.put(base+'/result',params=params,data=result_chunks()) as response:
            response.raise_for_status()
            await response.read()
        return {'frames':frames,'duration':frames/fps,'fps':fps,'falls':falls,'ai_settings':worker.settings_wire()}
    finally:
        if cap:
            cap.release()
        if encoder and encoder.poll() is None:
            encoder.kill()
            await asyncio.to_thread(encoder.wait)
