"""Durable test videos, leased GPU jobs, and confirmed video fall alerts."""
import json
import math
from pathlib import Path
import re
import shutil
import sqlite3
import time
import uuid

VIDEO_SUFFIXES = {'.mp4', '.m4v', '.mov', '.avi', '.mkv', '.webm'}
MAX_VIDEO_BYTES = 1024 * 1024 * 1024


class VideoLibrary:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / 'library.sqlite3')
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS videos (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, filename TEXT NOT NULL,
                suffix TEXT NOT NULL, status TEXT NOT NULL, created_at REAL NOT NULL,
                updated_at REAL NOT NULL, progress REAL NOT NULL DEFAULT 0,
                frames INTEGER NOT NULL DEFAULT 0, total_frames INTEGER NOT NULL DEFAULT 0,
                duration REAL NOT NULL DEFAULT 0, fps REAL NOT NULL DEFAULT 0,
                byte_count INTEGER NOT NULL DEFAULT 0, falls TEXT NOT NULL DEFAULT '[]',
                error TEXT, lease_token TEXT, lease_until REAL, deleted_at REAL
            );
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS video_fall_alerts (
                video_id TEXT NOT NULL, event INTEGER NOT NULL, position REAL NOT NULL,
                retry_at REAL NOT NULL DEFAULT 0, PRIMARY KEY (video_id, event)
            );
        ''')
        columns = {row['name'] for row in self.db.execute('PRAGMA table_info(videos)')}
        if 'ai_settings' not in columns:
            self.db.execute('ALTER TABLE videos ADD COLUMN ai_settings TEXT')
        if 'source_hash' not in columns:
            self.db.execute('ALTER TABLE videos ADD COLUMN source_hash TEXT')
        self.db.execute('CREATE INDEX IF NOT EXISTS video_source_hash ON videos(source_hash)')
        self.db.commit()
        for row in self.db.execute("SELECT id FROM videos WHERE status='uploading'").fetchall():
            self.discard_upload(row['id'])

    def directory(self, video_id):
        if not re.fullmatch('[a-f0-9]{32}', video_id):
            raise KeyError(video_id)
        directory = (self.root / video_id).resolve()
        if directory.parent != self.root:
            raise KeyError(video_id)
        return directory

    def row(self, video_id):
        self.directory(video_id)
        row = self.db.execute('SELECT * FROM videos WHERE id=? AND deleted_at IS NULL', (video_id,)).fetchone()
        if row is None:
            raise KeyError(video_id)
        return row

    def public(self, row):
        return {key: (json.loads(row[key]) if key in ('falls','ai_settings') and row[key] is not None else row[key])
                for key in ('id','title','filename','status','created_at','progress','frames',
                            'total_frames','duration','fps','byte_count','falls','error','ai_settings')}

    def list(self):
        return [self.public(row) for row in self.db.execute(
            "SELECT * FROM videos WHERE deleted_at IS NULL AND status!='uploading' ORDER BY created_at,id")]

    def create(self, filename, title):
        suffix = Path(filename).suffix.lower()
        if suffix not in VIDEO_SUFFIXES:
            raise ValueError('unsupported_format')
        title = title.strip()
        if not title or len(title) > 120 or len(filename) > 255:
            raise ValueError('invalid_title')
        video_id = uuid.uuid4().hex
        self.directory(video_id).mkdir()
        now = time.time()
        with self.db:
            self.db.execute('''INSERT INTO videos
                (id,title,filename,suffix,status,created_at,updated_at)
                VALUES (?,?,?,?,'uploading',?,?)''', (video_id,title,filename,suffix,now,now))
        return video_id, self.directory(video_id) / ('source' + suffix)

    def reusable(self, source_hash):
        rows = self.db.execute("""SELECT * FROM videos WHERE source_hash=? AND deleted_at IS NULL
            AND status IN ('ready','processing','queued')
            ORDER BY CASE status WHEN 'ready' THEN 0 WHEN 'processing' THEN 1 ELSE 2 END, created_at""",
            (source_hash,))
        return next((row for row in rows if row['status'] != 'ready' or
                     (self.directory(row['id'])/'result.mp4').is_file()), None)

    def unhashed(self, byte_count):
        return self.db.execute("""SELECT id,suffix FROM videos WHERE byte_count=? AND source_hash IS NULL
            AND deleted_at IS NULL AND status IN ('ready','processing','queued')""", (byte_count,)).fetchall()

    def remember_hash(self, video_id, source_hash):
        with self.db:
            self.db.execute('UPDATE videos SET source_hash=? WHERE id=? AND source_hash IS NULL',
                            (source_hash,video_id))

    def uploaded(self, video_id, byte_count, metadata, source_hash=None):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            existing = self.reusable(source_hash) if source_hash else None
            if not existing:
                self.db.execute("""UPDATE videos SET status='queued',byte_count=?,fps=?,duration=?,
                    total_frames=?,source_hash=?,updated_at=? WHERE id=? AND status='uploading'""",
                    (byte_count,metadata['fps'],metadata['duration'],metadata['frames'],source_hash,time.time(),video_id))
        if existing:
            self.discard_upload(video_id)
            return self.public(existing)
        return self.public(self.row(video_id))

    def discard_upload(self, video_id):
        row = self.row(video_id)
        if row['status'] != 'uploading':
            return
        directory = self.directory(video_id)
        (directory / ('source' + row['suffix'])).unlink(missing_ok=True)
        directory.rmdir()
        with self.db:
            self.db.execute("DELETE FROM videos WHERE id=? AND status='uploading'", (video_id,))

    def rename(self, video_id, title):
        self.row(video_id)
        if not isinstance(title,str):
            raise ValueError('invalid_title')
        title = title.strip()
        if not title or len(title) > 120:
            raise ValueError('invalid_title')
        with self.db:
            self.db.execute('UPDATE videos SET title=?,updated_at=? WHERE id=?', (title,time.time(),video_id))
        return self.public(self.row(video_id))

    def delete(self, video_id):
        self.row(video_id)
                                                                      
        with self.db:
            self.db.execute("UPDATE videos SET deleted_at=?,lease_token=NULL,lease_until=NULL WHERE id=?", (time.time(),video_id))
            self.db.execute('DELETE FROM video_fall_alerts WHERE video_id=?', (video_id,))

    def claim(self):
        now = time.time()
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute("""SELECT * FROM videos WHERE deleted_at IS NULL AND
                (status='queued' OR (status='processing' AND lease_until<?))
                ORDER BY created_at,id LIMIT 1""", (now,)).fetchone()
            if row is None:
                return None
            lease = uuid.uuid4().hex
            self.db.execute("""UPDATE videos SET status='processing',lease_token=?,lease_until=?,
                progress=0,error=NULL,updated_at=? WHERE id=?""", (lease,now+90,now,row['id']))
        return {**self.public(self.row(row['id'])), 'lease':lease}

    def check_lease(self, video_id, lease):
        row = self.row(video_id)
        if row['status'] != 'processing' or not lease or lease != row['lease_token']:
            raise PermissionError('stale_job')
        return row

    def progress(self, video_id, lease, progress, frames):
        self.check_lease(video_id, lease)
        with self.db:
            self.db.execute('UPDATE videos SET progress=?,frames=?,lease_until=?,updated_at=? WHERE id=?',
                (max(0.,min(.99,float(progress))),max(0,int(frames)),time.time()+90,time.time(),video_id))

    def finish(self, video_id, lease, report):
        self.check_lease(video_id, lease)
        duration = float(report['duration'])
        falls = report['falls']
        if not isinstance(falls,list) or not math.isfinite(duration) or duration <= 0 or any(
            isinstance(position,bool) or not isinstance(position,(int,float))
            or not math.isfinite(position) or not 0 <= position <= duration for position in falls
        ):
            raise ValueError('invalid_fall_report')
        with self.db:
            self.db.execute("""UPDATE videos SET status='ready',progress=1,frames=?,duration=?,
                fps=?,falls=?,ai_settings=?,error=NULL,lease_token=NULL,lease_until=NULL,updated_at=? WHERE id=?""",
                (int(report['frames']),duration,float(report['fps']),
                 json.dumps(falls),json.dumps(report.get('ai_settings')),time.time(),video_id))
            self.db.executemany('INSERT INTO video_fall_alerts(video_id,event,position) VALUES (?,?,?)',
                                ((video_id,event,position) for event,position in enumerate(falls,1)))
        return self.public(self.row(video_id))

    def fail(self, video_id, lease, error):
        self.check_lease(video_id, lease)
        with self.db:
            self.db.execute("UPDATE videos SET status='error',error=?,lease_token=NULL,lease_until=NULL WHERE id=?", (str(error)[:80],video_id))

    def import_legacy(self, source):
        if self.db.execute("SELECT 1 FROM settings WHERE key='legacy_imported'").fetchone():
            return
        source = Path(source)
        if source.is_file():
            video_id, destination = self.create('video.mp4','Video 1')
            shutil.copyfile(source,destination)
            self.uploaded(video_id,source.stat().st_size,{'fps':0,'duration':0,'frames':0})
        with self.db:
            self.db.execute("INSERT INTO settings VALUES ('legacy_imported','1')")

    def close(self):
        self.db.close()
