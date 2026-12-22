from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any


class UserError(Exception):
    """An error that should be shown to the user without a traceback."""


ILLEGAL_FILENAME_CHARS = re.compile(r'[\x00-\x1f<>:"/\\|?*]')
WHITESPACE_AND_SEPARATORS = re.compile(r"[\s_]+")
DASH_RUNS = re.compile(r"-{2,}")
EDGE_PUNCTUATION = " ._-"
WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def normalize_text(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip()


def clean_field(value: Any, fallback: str = "未识别", limit: int = 24) -> str:
    """Turn a model-provided phrase into one safe, compact filename token."""
    if value is None:
        value = ""
    text = normalize_text(str(value))
    text = ILLEGAL_FILENAME_CHARS.sub("", text)
    text = WHITESPACE_AND_SEPARATORS.sub("-", text)
    text = DASH_RUNS.sub("-", text)
    text = text.strip(EDGE_PUNCTUATION)
    if len(text) > limit:
        text = text[:limit].rstrip(EDGE_PUNCTUATION)
    return text or fallback


def clean_optional_field(value: Any, limit: int = 40) -> str:
    return clean_field(value, fallback="", limit=limit)


def validate_new_filename(name: str) -> tuple[bool, str]:
    """Validate a rendered filename (without extension)."""
    if not name:
        return False, "文件名为空"
    if any(ch in name for ch in '/\\'):
        return False, "文件名中不能包含目录分隔符"
    if ILLEGAL_FILENAME_CHARS.search(name):
        return False, "文件名包含非法字符"
    if name in {".", ".."}:
        return False, "文件名不能为 . 或 .."
    if name.endswith((" ", ".")):
        return False, "文件名不能以空格或句点结尾"
    stem = name.split(".", 1)[0].upper()
    if stem in WINDOWS_RESERVED:
        return False, f"{stem} 是 Windows 保留文件名"
    return True, ""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_text(path: Path, text: str) -> None:
    """Write UTF-8 text atomically on the same filesystem."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


def write_json(path: Path, payload: Any) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def natural_key(value: str) -> list[tuple[int, Any]]:
    """Sort text and numbers predictably without comparing int with str."""
    return [
        (0, int(part)) if part.isdigit() else (1, part.casefold())
        for part in re.split(r"(\d+)", value)
        if part
    ]


def safe_relative_path(value: str) -> Path:
    """Parse a plan/journal relative path and reject absolute or traversal paths."""
    if not isinstance(value, str) or not value or "\x00" in value:
        raise UserError("记录中存在空路径或非法路径。")
    candidate = Path(value)
    if candidate.is_absolute() or candidate.drive or candidate.root:
        raise UserError(f"记录中的路径不是相对路径：{value}")
    if any(part in {"..", ""} for part in candidate.parts):
        raise UserError(f"记录中的路径包含上级目录：{value}")
    return candidate


def configure_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
