"""Shared, validated UI/GPU settings. Confidence is person-detection confidence."""
import math

DEFAULT_AI_SETTINGS = {
    'verify_seconds': 1.5,
    'alert_on_lying': False,
    'overlay_skeleton': True,
    'overlay_bbox': True,
    'overlay_confidence': False,
}


def normalize_settings(value):
    required = set(DEFAULT_AI_SETTINGS) - {'alert_on_lying'}
    if (not isinstance(value,dict) or not required <= set(value)
            or set(value) - set(DEFAULT_AI_SETTINGS)):
        raise ValueError('Expected a complete AI settings object')
    value = {**DEFAULT_AI_SETTINGS, **value}
    seconds = value['verify_seconds']
    if (type(seconds) not in (int,float) or not math.isfinite(seconds)
            or not 0 <= seconds <= 2.5 or abs(seconds*10-round(seconds*10)) > 1e-8):
        raise ValueError('Verification time must be 0–2.5 seconds in 0.1-second steps')
    for key in ('alert_on_lying','overlay_skeleton','overlay_bbox','overlay_confidence'):
        if type(value[key]) is not bool:
            raise ValueError('AI switches must be boolean')
    return {**value,'verify_seconds':round(float(seconds),1)}


def settings_from_wire(value):
    if not isinstance(value,dict):
        raise ValueError('Invalid GPU settings')
    revision = value.get('revision',0)
    if type(revision) is not int or revision < 0:
        raise ValueError('Invalid settings revision')
    settings = normalize_settings({key:value[key] for key in DEFAULT_AI_SETTINGS if key in value})
    return settings, revision
