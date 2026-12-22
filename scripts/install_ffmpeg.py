"""Download the Windows FFmpeg essentials build into cutready/bin.

Usage (from a clone of the repository):
    python scripts/install_ffmpeg.py

The executable binaries are intentionally not stored in Git because the
Windows build contains files larger than GitHub's 100 MB file limit.
On macOS/Linux, install FFmpeg with your system package manager instead;
CutReady discovers ffmpeg/ffprobe from PATH.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path


FFMPEG_URL = os.environ.get(
    "CUTREADY_FFMPEG_URL",
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
)


def _member_matching(zf: zipfile.ZipFile, suffix: str, exclude: str = "") -> zipfile.ZipInfo | None:
    for info in zf.infolist():
        name = info.filename.replace("\\", "/").lower()
        if exclude and exclude in name:
            continue
        if name.endswith(suffix.lower()):
            return info
    return None


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    bin_dir = root / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        print("This installer is for Windows. On macOS/Linux install ffmpeg with your package manager.")
        return 2

    with tempfile.TemporaryDirectory(prefix="cutready-ffmpeg-") as temp_dir:
        archive = Path(temp_dir) / "ffmpeg.zip"
        print(f"Downloading FFmpeg from {FFMPEG_URL} ...", flush=True)
        try:
            urllib.request.urlretrieve(FFMPEG_URL, archive)
        except OSError as exc:
            print(f"Download failed: {exc}", file=sys.stderr)
            print("You can also download it manually and set CUTREADY_FFMPEG / CUTREADY_FFPROBE.", file=sys.stderr)
            return 1
        print(f"Downloaded {archive.stat().st_size / 1024 / 1024:.1f} MB; extracting ...", flush=True)
        with zipfile.ZipFile(archive) as zf:
            for suffix, filename, exclude in (
                ("/bin/ffmpeg.exe", "ffmpeg.exe", ""),
                ("/bin/ffprobe.exe", "ffprobe.exe", ""),
                ("/license", "FFMPEG_LICENSE.txt", ""),
                ("/readme.txt", "FFMPEG_BUILD_README.txt", "/bin/"),
            ):
                info = _member_matching(zf, suffix, exclude=exclude)
                if info is None:
                    print(f"Could not find {suffix} in the archive.", file=sys.stderr)
                    return 1
                with zf.open(info) as source, (bin_dir / filename).open("wb") as target:
                    shutil.copyfileobj(source, target)

    ffmpeg = bin_dir / "ffmpeg.exe"
    ffprobe = bin_dir / "ffprobe.exe"
    try:
        version = subprocess.run(
            [str(ffmpeg), "-version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"FFmpeg was extracted but could not be executed: {exc}", file=sys.stderr)
        return 1
    if version.returncode != 0:
        print("FFmpeg was extracted but failed its version check.", file=sys.stderr)
        return 1
    print((version.stdout or "").splitlines()[0] if version.stdout else "FFmpeg installed")
    print(f"Installed into {bin_dir}")
    print("Next: .\\cutready.cmd doctor")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
