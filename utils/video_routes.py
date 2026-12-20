"""Authenticated streaming upload, native video playback, and GPU job endpoints."""
import asyncio
import hashlib
import json
from pathlib import Path
from aiohttp import web
from utils.video_library import VideoLibrary, MAX_VIDEO_BYTES

LIBRARY = web.AppKey('video_library', VideoLibrary)

def hash_source(path):
    with path.open('rb') as original:
        return hashlib.file_digest(original,'sha256').hexdigest()


def probe_video(path):
    import cv2
    cap = cv2.VideoCapture(str(path))
    try:
        ok, _ = cap.read()
        if not ok:
            raise ValueError('invalid_video')
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.
        frames = max(0,int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
        return {'fps':fps,'frames':frames,'duration':frames/fps}
    finally:
        cap.release()


def fall_photo_jpeg(paths, position):
    import cv2
    from ai.source_snapshot import encode_video_evidence
    for path in paths:
        if not path.is_file():
            continue
        cap = cv2.VideoCapture(str(path))
        try:
            fps = cap.get(cv2.CAP_PROP_FPS)
            if fps <= 0:
                continue
            cap.set(cv2.CAP_PROP_POS_FRAMES, round(position*fps))
            ok, frame = cap.read()
            if ok:
                photo = encode_video_evidence(frame)
                if photo:
                    return photo
        finally:
            cap.release()


def register_video_routes(app, root, token, publish, settings_provider=None):
    library = VideoLibrary(Path(root)/'data/videos')
    app[LIBRARY] = library

    @web.middleware
    async def errors(request, handler):
        if request.path.startswith(('/videos','/video-jobs')):
            if request.query.get('token') != token:
                raise web.HTTPForbidden()
            try:
                return await handler(request)
            except KeyError:
                raise web.HTTPNotFound(text='Không tìm thấy video')
            except PermissionError:
                raise web.HTTPGone(text='Tác vụ đã bị hủy')
            except (ValueError,TypeError) as error:
                messages = {'unsupported_format':'Định dạng video chưa được hỗ trợ',
                            'invalid_title':'Tên video cần từ 1 đến 120 ký tự',
                            'invalid_video':'Không đọc được video này'}
                raise web.HTTPUnprocessableEntity(text=messages.get(str(error),'Dữ liệu video không hợp lệ'))
        return await handler(request)
    app.middlewares.append(errors)

    def changed():
        publish({'type':'videos-changed'})

    async def listing(request):
        return web.json_response(library.list())

    async def upload(request):
        filename = request.query.get('filename','video.mp4')
        title = request.query.get('title',Path(filename).stem)
        video_id, destination = library.create(filename,title)
        size = 0
        digest = hashlib.sha256()
        try:
            with destination.open('wb') as output:
                async for chunk in request.content.iter_chunked(1024*1024):
                    size += len(chunk)
                    if size > MAX_VIDEO_BYTES:
                        raise web.HTTPRequestEntityTooLarge(max_size=MAX_VIDEO_BYTES,actual_size=size)
                    digest.update(chunk)
                    output.write(chunk)
            source_hash = digest.hexdigest()
            existing = library.reusable(source_hash)
            if existing is None:
                for previous in library.unhashed(size):
                    source = library.directory(previous['id'])/('source'+previous['suffix'])
                    try:
                        previous_hash = await asyncio.to_thread(hash_source,source)
                    except FileNotFoundError:
                        continue
                    library.remember_hash(previous['id'],previous_hash)
                    if previous_hash == source_hash:
                        existing = library.reusable(source_hash)
                        if existing:
                            break
            if existing:
                library.discard_upload(video_id)
                return web.json_response(library.public(existing))
            metadata = await asyncio.to_thread(probe_video,destination)
            item = library.uploaded(video_id,size,metadata,source_hash)
        except BaseException:
            library.discard_upload(video_id)
            raise
        changed()
        return web.json_response(item,status=201 if item['id'] == video_id else 200)

    async def rename(request):
        item = library.rename(request.match_info['id'],(await request.json())['title'])
        changed()
        return web.json_response(item)

    async def delete(request):
        library.delete(request.match_info['id'])
        changed()
        return web.json_response({'deleted':True})

    async def content(request):
        row = library.row(request.match_info['id'])
        if row['status'] != 'ready':
            raise web.HTTPConflict(text='Video đang được xử lý')
        return web.FileResponse(library.directory(row['id'])/'result.mp4',
            headers={'Content-Type':'video/mp4','Cache-Control':'private, max-age=86400'})

    async def fall_photo(request):
        row = library.row(request.match_info['id'])
        index = int(request.match_info['event']) - 1
        falls = json.loads(row['falls'])
        if row['status'] != 'ready' or not 0 <= index < len(falls):
            raise web.HTTPNotFound()
        directory = library.directory(row['id'])
        jpeg = await asyncio.to_thread(fall_photo_jpeg,
            (directory/('source'+row['suffix']),directory/'result.mp4'),falls[index])
        if not jpeg:
            raise web.HTTPNotFound()
        return web.Response(body=jpeg,content_type='image/jpeg',
                            headers={'Cache-Control':'no-store'})

    async def claim(request):
        job = library.claim()
        if job:
            if settings_provider:
                job['settings'] = settings_provider()
            changed()
        return web.json_response(job)

    async def source(request):
        row = library.check_lease(request.match_info['id'],request.query.get('lease'))
        return web.FileResponse(library.directory(row['id'])/('source'+row['suffix']))

    async def progress(request):
        payload = await request.json()
        library.progress(request.match_info['id'],payload.get('lease'),payload.get('progress',0),payload.get('frames',0))
        changed()
        return web.json_response({'ok':True})

    async def result(request):
        video_id, lease = request.match_info['id'],request.query.get('lease')
        library.check_lease(video_id,lease)
        temporary = library.directory(video_id)/(lease+'.upload')
        try:
            size = 0
            with temporary.open('wb') as output:
                async for chunk in request.content.iter_chunked(1024*1024):
                    size += len(chunk)
                    if size > MAX_VIDEO_BYTES:
                        raise web.HTTPRequestEntityTooLarge(max_size=MAX_VIDEO_BYTES,actual_size=size)
                    output.write(chunk)
            await asyncio.to_thread(probe_video,temporary)
            library.check_lease(video_id,lease)
            temporary.replace(library.directory(video_id)/'result.mp4')
        finally:
            temporary.unlink(missing_ok=True)
        return web.json_response({'ok':True})

    async def complete(request):
        payload = await request.json()
        video_id = request.match_info['id']
        library.check_lease(video_id,payload.get('lease'))
        if not (library.directory(video_id)/'result.mp4').is_file():
            raise ValueError('missing_result')
        item = library.finish(video_id,payload['lease'],payload['report'])
        changed()
        return web.json_response(item)

    async def failed(request):
        payload = await request.json()
        library.fail(request.match_info['id'],payload.get('lease'),payload.get('error','processing_failed'))
        changed()
        return web.json_response({'ok':True})

    async def startup(app):
        library.import_legacy(Path(root)/'video.mp4')

    async def cleanup(app):
        library.close()

    app.router.add_get('/videos',listing)
    app.router.add_post('/videos',upload)
    app.router.add_patch('/videos/{id}',rename)
    app.router.add_delete('/videos/{id}',delete)
    app.router.add_get('/videos/{id}/content',content)
    app.router.add_get(r'/videos/{id}/fall-photo/{event:[0-9]{1,9}}',fall_photo)
    app.router.add_post('/video-jobs/claim',claim)
    app.router.add_get('/video-jobs/{id}/source',source)
    app.router.add_post('/video-jobs/{id}/progress',progress)
    app.router.add_put('/video-jobs/{id}/result',result)
    app.router.add_post('/video-jobs/{id}/complete',complete)
    app.router.add_post('/video-jobs/{id}/failed',failed)
    app.on_startup.append(startup)
    app.on_cleanup.append(cleanup)
