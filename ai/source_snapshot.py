"""On-demand original-resolution JPEG, independent of display quality."""
import asyncio
import time

import cv2


def encode_video_evidence(image):
    while True:
        for quality in (95,90,85,80,72,62,50,40):
            ok, jpeg = cv2.imencode('.jpg',image,[cv2.IMWRITE_JPEG_QUALITY,quality])
            if ok and jpeg.nbytes <= 1024*1024:
                return jpeg.tobytes()
        if min(image.shape[:2]) <= 240:
            return None
        image = cv2.resize(image,None,fx=.75,fy=.75,interpolation=cv2.INTER_AREA)


async def send_source_snapshot(worker, payload, send):
    request_id = payload.get('request_id')
    if not isinstance(request_id, str) or len(request_id) != 32:
        return
    source = worker.latest_source
    generation = worker.generation
    if (not worker.enabled or source is None or source[1] != generation
            or payload.get('generation') != generation or time.monotonic() - source[3] > 2):
        await send({'type': 'snapshot-unavailable', 'request_id': request_id})
        return
    def encode():
        ok, jpeg = cv2.imencode('.jpg', source[0], [cv2.IMWRITE_JPEG_QUALITY, 95])
        return jpeg.tobytes() if ok else None
    jpeg = await asyncio.to_thread(encode)
    if jpeg is None or not worker.enabled or worker.generation != generation:
        await send({'type': 'snapshot-unavailable', 'request_id': request_id})
        return
    await send({'type': 'snapshot', 'request_id': request_id, 'generation': generation}, jpeg)
