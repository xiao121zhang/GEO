"""Compatibility facade for the split video diagnosis pipeline."""

from app.diagnosis.video import audio as _audio
from app.diagnosis.video import ffmpeg as _ffmpeg
from app.diagnosis.video import pipeline as _pipeline
from app.diagnosis.video import prompts as _prompts
from app.diagnosis.video import review as _review
from app.diagnosis.video import timeline as _timeline
from app.diagnosis.video import vision as _vision

for _module in (_audio, _ffmpeg, _pipeline, _prompts, _review, _timeline, _vision):
    globals().update({name: getattr(_module, name) for name in dir(_module) if name.startswith("_") and name != "__name__"})
    globals().update({name: getattr(_module, name) for name in getattr(_module, "__dict__", {}) if not name.startswith("_")})
