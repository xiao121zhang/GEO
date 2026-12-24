"""Compatibility facade for the split video diagnosis pipeline."""

from app.diagnosis.video import audio as _audio
from app.diagnosis.video import ffmpeg as _ffmpeg
from app.diagnosis.video import pipeline as _pipeline
from app.diagnosis.video import prompts as _prompts
from app.diagnosis.video import review as _review
from app.diagnosis.video import timeline as _timeline
from app.diagnosis.video import vision as _vision

for _module in (_audio, _ffmpeg, _pipeline, _prompts, _review, _timeline, _vision):
    # 保留旧的私有辅助函数导入，但不能覆盖本模块的 __spec__、__file__ 等元数据。
    globals().update({name: value for name, value in vars(_module).items() if not name.startswith("__")})
