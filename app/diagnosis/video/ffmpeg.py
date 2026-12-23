from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import config

logger = logging.getLogger(__name__)


def _resolve_ffmpeg_bin() -> str:
    """解析可用的 ffmpeg 可执行路径：环境变量 > 系统 PATH > imageio-ffmpeg 内置二进制。"""
    if config.FFMPEG_PATH and Path(config.FFMPEG_PATH).exists():
        return config.FFMPEG_PATH
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    return ""


def _resolve_ffprobe_bin(ffmpeg_bin: str) -> str:
    if config.FFPROBE_PATH and Path(config.FFPROBE_PATH).exists():
        return config.FFPROBE_PATH
    found = shutil.which("ffprobe")
    if found:
        return found
    if ffmpeg_bin:
        cand = Path(ffmpeg_bin).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if cand.exists():
            return str(cand)
    return ""


def _run_subprocess(cmd: list[str], timeout_sec: int = 120) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout_sec,
        check=False,
    )


def probe_video_file(video_path: Path) -> dict[str, Any]:
    """探测视频时长、分辨率与音轨状态（优先 ffprobe，回退 ffmpeg -i 解析 stderr）。"""
    ffmpeg_bin = _resolve_ffmpeg_bin()
    if not ffmpeg_bin:
        raise RuntimeError("当前运行环境未找到 ffmpeg，请安装 ffmpeg 或通过清华源安装 imageio-ffmpeg")
    ffprobe_bin = _resolve_ffprobe_bin(ffmpeg_bin)

    duration = 0.0
    width = 0
    height = 0
    has_audio = False

    if ffprobe_bin:
        proc = _run_subprocess(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-show_entries",
                "format=duration:stream=index,codec_type,codec_name,width,height,duration",
                "-of",
                "json",
                str(video_path),
            ],
            timeout_sec=30,
        )
        if proc.returncode == 0 and proc.stdout:
            try:
                info = json.loads(proc.stdout.decode("utf-8", errors="replace"))
                fmt = info.get("format") or {}
                if fmt.get("duration"):
                    duration = float(fmt["duration"])
                for st in info.get("streams") or []:
                    ctype = st.get("codec_type")
                    if ctype == "video" and not width:
                        width = int(st.get("width") or 0)
                        height = int(st.get("height") or 0)
                        if not duration and st.get("duration"):
                            duration = float(st["duration"])
                    elif ctype == "audio":
                        has_audio = True
            except Exception:
                logger.exception("ffprobe 返回元数据解析失败，尝试 ffmpeg 探测")

    if duration <= 0:
        proc = _run_subprocess([ffmpeg_bin, "-i", str(video_path)], timeout_sec=30)
        stderr = proc.stderr.decode("utf-8", errors="replace")
        m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
        if m_dur:
            duration = int(m_dur.group(1)) * 3600 + int(m_dur.group(2)) * 60 + float(m_dur.group(3))
        m_dim = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", stderr)
        if m_dim:
            width = int(m_dim.group(1))
            height = int(m_dim.group(2))
        if re.search(r"Stream #\d+:\d+.*Audio:", stderr):
            has_audio = True

    if duration <= 0:
        raise ValueError("视频文件损坏或编码格式不可读，请重新导出为 MP4、MOV 或 WebM 后再上传")
    if duration > config.VIDEO_MAX_DURATION_SECONDS:
        raise ValueError(f"视频时长（{int(duration)}秒）超过系统限制（{config.VIDEO_MAX_DURATION_SECONDS}秒）")

    return {
        "duration": round(duration, 2),
        "width": width,
        "height": height,
        "has_audio": has_audio,
        "ffmpeg_bin": ffmpeg_bin,
    }


def _extract_window_frames_sync(
    ffmpeg_bin: str,
    video_path: Path,
    start: float,
    end: float,
    fps: float,
    out_dir: Path,
) -> tuple[list[dict[str, Any]], list[str], int]:
    """使用 ffmpeg 抽取单个时间窗的帧（长边 ≤ 960px，JPEG），不足 4 帧时用尾帧补齐。"""
    win_dur = max(0.2, end - start)
    expected_frames = max(1, math.ceil(win_dur * fps))
    pattern = str(out_dir / "frame-%03d.jpg")
    vf = (
        f"trim=duration={win_dur:.3f},setpts=PTS-STARTPTS,"
        f"fps={fps}:start_time=0:round=up,"
        "scale=w='min(960,iw)':h='min(960,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"
    )
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{start:.3f}",
        "-i",
        str(video_path),
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        vf,
        "-q:v",
        "4",
        "-threads",
        "2",
        "-frames:v",
        str(expected_frames),
        pattern,
    ]
    proc = _run_subprocess(cmd, timeout_sec=60)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ffmpeg 抽帧失败: {err[:200]}")

    frame_files = sorted(out_dir.glob("frame-*.jpg"))
    if not frame_files:
        raise RuntimeError("该时间窗未抽取到有效视频帧")

    step = 1.0 / fps
    real_count = len(frame_files)
    labels: list[dict[str, Any]] = []
    data_urls: list[str] = []
    total_bytes = 0
    for idx, fp in enumerate(frame_files):
        raw = fp.read_bytes()
        total_bytes += len(raw)
        if total_bytes > 6 * 1024 * 1024:
            raise RuntimeError("VIDEO_CAPACITY: 单窗帧总大小超过 6MB")
        t_s = round(start + idx * step, 2)
        t_e = round(min(end, start + (idx + 1) * step), 2)
        labels.append({"frame": idx + 1, "t_start": t_s, "t_end": t_e})
        data_urls.append("data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii"))

    # 不足 4 帧时用尾帧补齐（仅用于满足多帧视频接口最低帧数，补齐帧不写入 frame_labels）
    while len(data_urls) < 4:
        data_urls.append(data_urls[-1])

    return labels, data_urls, real_count


def _extract_audio_chunk_sync(
    ffmpeg_bin: str,
    video_path: Path,
    start: float,
    length: float,
    out_mp3: Path,
) -> tuple[bool, bytes]:
    """提取 180 秒单声道 16kHz 32kbps MP3，并通过 astats 检测数字静音。返回 `(is_silent, mp3_bytes)`。"""
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-ss",
        f"{start:.3f}",
        "-i",
        str(video_path),
        "-t",
        f"{length:.3f}",
        "-map",
        "0:a:0",
        "-vn",
        "-af",
        "astats=measure_perchannel=none:measure_overall=Peak_level",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "32k",
        "-y",
        str(out_mp3),
    ]
    proc = _run_subprocess(cmd, timeout_sec=90)
    stderr = proc.stderr.decode("utf-8", errors="replace")
    if proc.returncode != 0 or not out_mp3.exists():
        raise RuntimeError(f"ffmpeg 音轨提取失败: {stderr[-200:]}")
    if re.search(r"Peak level dB:\s*-inf", stderr, re.I):
        return True, b""
    return False, out_mp3.read_bytes()
