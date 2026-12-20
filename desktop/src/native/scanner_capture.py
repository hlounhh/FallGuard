import os
os.environ["OPENCV_LOG_LEVEL"] = "SILENT"
import struct
import sys
import time
import cv2

camera = cv2.VideoCapture(0, cv2.CAP_DSHOW)
try:
    if not camera.isOpened():
        camera.release()
        camera = cv2.VideoCapture(0, cv2.CAP_MSMF)
    if not camera.isOpened():
        sys.stdout.buffer.write(struct.pack(">I", 0))
        sys.stdout.buffer.flush()
        sys.exit(2)
    camera.set(cv2.CAP_PROP_FRAME_WIDTH, 960)
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    while True:
        started = time.monotonic()
        ok, frame = camera.read()
        if not ok:
            break
        ok, image = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok:
            continue
        data = image.tobytes()
        sys.stdout.buffer.write(struct.pack(">I", len(data)))
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        time.sleep(max(0, 0.16 - (time.monotonic() - started)))
except (BrokenPipeError, OSError):
    pass
finally:
    camera.release()
