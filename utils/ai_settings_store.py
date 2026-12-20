"""Atomic durable AI settings; memory changes only after the file is committed."""
import json
import logging
import os
from pathlib import Path
import uuid

from ai.runtime_settings import DEFAULT_AI_SETTINGS, normalize_settings, settings_from_wire


class AISettingsStore:
    def __init__(self,path):
        self.path = Path(path)
        self.settings = dict(DEFAULT_AI_SETTINGS)
        self.revision = 0
        try:
            self.settings,self.revision = settings_from_wire(json.loads(self.path.read_text(encoding='utf-8')))
        except FileNotFoundError:
            pass
        except (OSError,ValueError,KeyError):
            logging.getLogger(__name__).warning('Invalid AI settings file; using default AI settings')

    def snapshot(self):
        return {**self.settings,'revision':self.revision}

    def update(self,value):
        settings = normalize_settings(value)
        revision = self.revision + int(settings != self.settings)
        snapshot = {**settings,'revision':revision}
        self.path.parent.mkdir(parents=True,exist_ok=True)
        temporary = self.path.with_name(self.path.name+'.'+uuid.uuid4().hex+'.tmp')
        try:
            with temporary.open('w',encoding='utf-8') as file:
                json.dump(snapshot,file,ensure_ascii=False,indent=2)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary,self.path)
        finally:
            temporary.unlink(missing_ok=True)
        self.settings,self.revision = settings,revision
        return snapshot
