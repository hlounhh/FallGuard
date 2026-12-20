import os
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|max_delay;0|reorder_queue_size;0|analyzeduration;100000")
import sys
import time
import cv2
import queue
import threading


def live_frames(cap, fps):
    frames = queue.Queue(maxsize=3)
    stopped = threading.Event()

    def decode():
        try:
            while not stopped.is_set():
                ok, frame = cap.read()
                if not ok:
                    break
                if frames.full():
                    try: frames.get_nowait()
                    except queue.Empty: pass
                frames.put_nowait((frame,time.monotonic()))
        finally:
            cap.release()
            stopped.set()

    reader = threading.Thread(target=decode,daemon=True)
    reader.start()
    interval = 1/max(1.,min(30.,fps))
    deadline = 0.
    try:
        while not stopped.is_set() or not frames.empty():
            try: frame, decoded = frames.get(timeout=.1)
            except queue.Empty: continue
            delay = deadline-time.monotonic()
            if delay>0: time.sleep(delay)
            now = time.monotonic()
            if now-decoded>.25:
                continue
            yield frame
            deadline = now+interval
    finally:
        stopped.set()
        reader.join(timeout=6)


def file_frames(cap,fps):
    deadline = time.monotonic()
    try:
        while True:
            ok, frame = cap.read()
            if not ok:break
            delay=deadline-time.monotonic()
            if delay>0:time.sleep(delay)
            yield frame
            deadline+=1/fps
    finally:
        cap.release()

def decoder_placeholder(frame):
    sample = cv2.resize(frame, (64, 36), interpolation=cv2.INTER_NEAREST)
    mean, deviation = cv2.meanStdDev(sample)
                                                                              
    return (all(120 < float(v[0]) < 138 for v in mean)
            and max(float(v[0]) for v in deviation) < 10
            and cv2.countNonZero(cv2.inRange(sample, (115, 115, 115), (142, 142, 142))) > sample.shape[0] * sample.shape[1] * .94)


def run(url, width=960, fps=10., quality=80):
    cv2.setNumThreads(1)
    is_file = not url.lower().startswith(("rtsp://", "http://", "https://"))
    options = [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000 if is_file else 9000,
               cv2.CAP_PROP_READ_TIMEOUT_MSEC, 3500, cv2.CAP_PROP_N_THREADS, 2]
    for acceleration in (cv2.VIDEO_ACCELERATION_ANY, cv2.VIDEO_ACCELERATION_NONE):
        cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG,
                              options + [cv2.CAP_PROP_HW_ACCELERATION, acceleration])
        if not cap.isOpened():
            cap.release()
            continue
        if emit_frames(cap, is_file, width, fps, quality):
            return 0
    return 2


def emit_frames(cap, is_file, width, fps, quality):
    print(f"FallGuard video: acceleration={int(cap.get(cv2.CAP_PROP_HW_ACCELERATION))} "
          f"decoder_threads={int(cap.get(cv2.CAP_PROP_N_THREADS))} opencv_threads={cv2.getNumThreads()}",
          file=sys.stderr, flush=True)
    fps_src = cap.get(cv2.CAP_PROP_FPS) or 25.
    images = file_frames(cap,max(1.,min(fps_src,fps,30.))) if is_file else live_frames(cap,fps)
    invalid_since = None
    published = False
    try:
        for frame in images:
            if not is_file and decoder_placeholder(frame):
                if invalid_since is None:
                    invalid_since = time.monotonic()
                if time.monotonic() - invalid_since > 2:
                    return False
                continue
            invalid_since = None
            h, w = frame.shape[:2]
            if w > width:
                interpolation = cv2.INTER_AREA if quality >= 90 else cv2.INTER_LINEAR
                frame = cv2.resize(frame, (width, max(1, round(h * width / w))),
                                   interpolation=interpolation)
            ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
            if ok:
                sys.stdout.buffer.write(encoded.tobytes())
                sys.stdout.buffer.flush()
                published = True
    finally:
        images.close()
    return is_file or published


if __name__ == "__main__":
    try:
        url = (sys.stdin.buffer.readline(65537).decode("utf-8").rstrip("\r\n")
               if sys.argv[1] == "--stdin-url" else sys.argv[1])
        if not url or len(url) > 16384:
            sys.exit(2)
        width = int(sys.argv[2]) if len(sys.argv) > 2 else 960
        fps = float(sys.argv[3]) if len(sys.argv) > 3 else 10.
        quality = int(sys.argv[4]) if len(sys.argv) > 4 else 80
    except (UnicodeDecodeError, ValueError, IndexError):
        sys.exit(2)
    sys.exit(run(url, width, fps, quality))
