from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import time
import uuid
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any

from .util import UserError


VIDEO_EXTENSIONS = {
    ".3gp",
    ".avi",
    ".flv",
    ".m2ts",
    ".m4v",
    ".mkv",
    ".mov",
    ".mp4",
    ".mpeg",
    ".mpg",
    ".mts",
    ".mxf",
    ".ts",
    ".webm",
    ".wmv",
}

CELL_WIDTH = 576
CELL_HEIGHT = 324
GRID_COLUMNS = 3
GRID_PADDING = 6
GRID_MARGIN = 6


class MediaError(Exception):
    """A single media file could not be probed or sampled."""


def _subprocess_flags() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def find_media_tools(
    ffmpeg: str | None = None, ffprobe: str | None = None
) -> tuple[str | None, str | None, list[str]]:
    """Locate ffmpeg/ffprobe from explicit paths, env vars, bundle, or PATH."""
    problems: list[str] = []
    bundle_dir = Path(__file__).resolve().parent.parent / "bin"
    exe_suffix = ".exe" if os.name == "nt" else ""

    def resolve(explicit: str | None, env_name: str, exe_name: str) -> str | None:
        if explicit:
            candidate = Path(explicit).expanduser()
            if candidate.is_file():
                return str(candidate.resolve())
            problems.append(f"指定的 {exe_name} 不存在：{candidate}")
            return None
        env_value = os.environ.get(env_name, "").strip()
        if env_value:
            candidate = Path(env_value).expanduser()
            if candidate.is_file():
                return str(candidate.resolve())
            problems.append(f"环境变量 {env_name} 指向的文件不存在：{candidate}")
        bundled = bundle_dir / f"{exe_name}{exe_suffix}"
        if bundled.is_file():
            return str(bundled.resolve())
        found = shutil.which(exe_name)
        if found:
            return found
        return None

    ffmpeg_path = resolve(ffmpeg, "CUTREADY_FFMPEG", "ffmpeg")
    ffprobe_path = resolve(ffprobe, "CUTREADY_FFPROBE", "ffprobe")
    if not ffmpeg_path:
        problems.append("找不到 ffmpeg.exe；可将 FFmpeg 放到工具包 bin 目录，或设置 CUTREADY_FFMPEG")
    if not ffprobe_path:
        problems.append("找不到 ffprobe.exe；可将 FFmpeg 放到工具包 bin 目录，或设置 CUTREADY_FFPROBE")
    return ffmpeg_path, ffprobe_path, problems


def _run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        **_subprocess_flags(),
    )


def _parse_fps(value: Any) -> float | None:
    if not value or value in {"0/0", "N/A"}:
        return None
    try:
        parsed = float(Fraction(str(value)))
    except (ValueError, ZeroDivisionError):
        return None
    if parsed <= 0 or parsed > 1000:
        return None
    return parsed


def _parse_creation_time(raw: Any) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    if not text or text.lower() in {"n/a", "unknown"}:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.year < 1970 or parsed.year > 2200:
        return None
    if parsed.tzinfo is None:
        return parsed
    return parsed.astimezone()


def _creation_date_from_record(raw: dict[str, Any]) -> datetime | None:
    candidates: list[Any] = []
    format_tags = {str(k).lower(): v for k, v in (raw.get("format", {}).get("tags") or {}).items()}
    candidates.append(format_tags.get("creation_time"))
    for stream in raw.get("streams", []):
        if stream.get("codec_type") == "video":
            stream_tags = {str(k).lower(): v for k, v in (stream.get("tags") or {}).items()}
            candidates.append(stream_tags.get("creation_time"))
            break
    for candidate in candidates:
        parsed = _parse_creation_time(candidate)
        if parsed is not None:
            return parsed
    return None


def _camera_from_tags(raw: dict[str, Any]) -> str:
    format_tags = {str(k).lower(): v for k, v in (raw.get("format", {}).get("tags") or {}).items()}
    model = ""
    for key in ("com.apple.quicktime.model", "com.android.model", "model"):
        value = format_tags.get(key)
        if isinstance(value, str) and value.strip():
            model = value.strip()
            break
    return model


def probe_video(path: Path, ffprobe_path: str, timeout: int = 60) -> dict[str, Any]:
    cmd = [
        ffprobe_path,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        result = _run(cmd, timeout)
    except subprocess.TimeoutExpired as exc:
        raise MediaError("ffprobe 读取媒体信息超时") from exc
    if result.returncode != 0:
        detail = (result.stderr or "").strip().splitlines()
        raise MediaError("ffprobe 无法读取该文件" + (f"：{detail[-1][:240]}" if detail else ""))
    try:
        raw = json.loads(result.stdout)
    except ValueError as exc:
        raise MediaError("ffprobe 返回了无法解析的数据") from exc

    video_stream = None
    for stream in raw.get("streams", []):
        if stream.get("codec_type") != "video":
            continue
        disposition = stream.get("disposition") or {}
        if disposition.get("attached_pic"):
            continue
        video_stream = stream
        break
    if video_stream is None:
        raise MediaError("文件中没有可采样的视频流")

    format_info = raw.get("format") or {}
    duration_raw = format_info.get("duration") or video_stream.get("duration")
    try:
        duration = float(duration_raw)
    except (TypeError, ValueError):
        duration = 0.0
    for stream in raw.get("streams", []):
        if stream is video_stream:
            stream_duration = stream.get("duration")
            try:
                value = float(stream_duration)
                if value > 0:
                    duration = value
                    break
            except (TypeError, ValueError):
                pass
    if not math.isfinite(duration) or duration <= 0:
        raise MediaError("无法确定视频时长")
    if duration > 24 * 3600:
        raise MediaError("视频时长超过 24 小时，已拒绝自动处理")

    width = int(video_stream.get("width") or 0)
    height = int(video_stream.get("height") or 0)
    fps = _parse_fps(video_stream.get("avg_frame_rate")) or _parse_fps(video_stream.get("r_frame_rate"))
    creation_time = _creation_date_from_record(raw)
    stat = path.stat()
    return {
        "duration": round(duration, 3),
        "width": width,
        "height": height,
        "fps": round(fps, 3) if fps else None,
        "creation_time": creation_time.isoformat() if creation_time else None,
        "camera": _camera_from_tags(raw),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "birthtime_ns": int(getattr(stat, "st_birthtime", 0) or 0),
    }


def grid_capacity(sample_count: int) -> int:
    return int(math.ceil(int(sample_count) / GRID_COLUMNS)) * GRID_COLUMNS


def _scale_pad_filter() -> str:
    return (
        f"scale={CELL_WIDTH}:{CELL_HEIGHT}:force_original_aspect_ratio=decrease,"
        f"pad={CELL_WIDTH}:{CELL_HEIGHT}:(ow-iw)/2:(oh-ih)/2:color=black"
    )


def _tile_filter(rows: int) -> str:
    return (
        f"tile={GRID_COLUMNS}x{rows}:padding={GRID_PADDING}:margin={GRID_MARGIN}:color=black"
    )


def extract_contact_sheet(
    media_path: Path,
    duration: float,
    sheet_path: Path,
    ffmpeg_path: str,
    sample_count: int = 9,
    timeout: int = 120,
    refresh: bool = False,
    prefer_seek: bool = False,
) -> int:
    """Create a row-major contact sheet and return the number of grid cells.

    prefer_seek avoids decoding an entire high-resolution/long file. It seeks to
    the middle of each time slice instead, which is much faster for large source
    cutready at the cost of a few more short FFmpeg processes.
    """
    capacity = grid_capacity(sample_count)
    rows = capacity // GRID_COLUMNS
    if sheet_path.is_file() and sheet_path.stat().st_size > 0 and not refresh:
        return capacity
    sheet_path.parent.mkdir(parents=True, exist_ok=True)
    if refresh:
        try:
            sheet_path.unlink()
        except FileNotFoundError:
            pass

    # One-process sampling is efficient for small files, but FFmpeg still decodes
    # the whole video; large 4K footage is much faster with per-slice seeks below.
    if not prefer_seek:
        fps = capacity / max(duration, 0.05)
        fast_filter = f"fps={fps:.8f},{_scale_pad_filter()},{_tile_filter(rows)}"
        fast_cmd = [
            ffmpeg_path,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-i",
            str(media_path),
            "-vf",
            fast_filter,
            "-frames:v",
            "1",
            "-q:v",
            "3",
            str(sheet_path),
        ]
        try:
            result = _run(fast_cmd, timeout)
        except subprocess.TimeoutExpired as exc:
            raise MediaError("FFmpeg 抽帧超时") from exc
        if result.returncode == 0 and sheet_path.is_file() and sheet_path.stat().st_size > 0:
            return capacity

    # Robust fallback: seek to the middle of each time slice, then tile the stills.
    try:
        sheet_path.unlink()
    except FileNotFoundError:
        pass
    temp_dir = sheet_path.parent / f".frames-{sheet_path.stem}-{uuid.uuid4().hex[:8]}"
    temp_dir.mkdir(parents=True, exist_ok=False)
    try:
        for index in range(capacity):
            timestamp = min(
                max(duration * (index + 0.5) / capacity, 0.0),
                max(duration - 0.04, 0.0),
            )
            frame_path = temp_dir / f"frame_{index:03d}.jpg"
            frame_cmd = [
                ffmpeg_path,
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-y",
                "-ss",
                f"{timestamp:.3f}",
                "-i",
                str(media_path),
                "-frames:v",
                "1",
                "-vf",
                _scale_pad_filter(),
                "-q:v",
                "3",
                str(frame_path),
            ]
            frame_result = _run(frame_cmd, timeout)
            if frame_result.returncode != 0 or not frame_path.is_file():
                detail = (frame_result.stderr or "").strip().splitlines()
                raise MediaError("FFmpeg 无法抽取视频画面" + (f"：{detail[-1][:240]}" if detail else ""))
        tile_cmd = [
            ffmpeg_path,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-framerate",
            "1",
            "-start_number",
            "0",
            "-i",
            str(temp_dir / "frame_%03d.jpg"),
            "-vf",
            _tile_filter(rows),
            "-frames:v",
            "1",
            "-q:v",
            "3",
            str(sheet_path),
        ]
        tile_result = _run(tile_cmd, timeout)
        if tile_result.returncode != 0 or not sheet_path.is_file() or sheet_path.stat().st_size == 0:
            detail = (tile_result.stderr or "").strip().splitlines()
            raise MediaError("无法生成联系表" + (f"：{detail[-1][:240]}" if detail else ""))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
    return capacity


def ffmpeg_version(ffmpeg_path: str, timeout: int = 15) -> str:
    try:
        result = _run([ffmpeg_path, "-version"], timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UserError(f"无法运行 FFmpeg：{exc}") from exc
    if result.returncode != 0:
        raise UserError("FFmpeg 无法正常运行")
    lines = (result.stdout or "").splitlines()
    return lines[0].strip() if lines else "ffmpeg (version unknown)"


def local_date_string(iso_value: str | None) -> str:
    """Return local YYYYMMDD for an ISO timestamp, or an empty string."""
    if not iso_value:
        return ""
    parsed = _parse_creation_time(iso_value)
    if parsed is None:
        return ""
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone()
    return parsed.strftime("%Y%m%d")


def file_modified_date(timestamp_ns: int) -> str:
    return datetime.fromtimestamp(timestamp_ns / 1_000_000_000, tz=timezone.utc).astimezone().strftime("%Y%m%d")
