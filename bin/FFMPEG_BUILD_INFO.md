# Bundled FFmpeg build

- Build: `ffmpeg 9.1-essentials_build-www.gyan.dev`
- Provider: Gyan.dev, <https://www.gyan.dev/ffmpeg/builds/>
- Download source: <https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip>
- Downloaded: 2026-12-22
- Bundled files: `ffmpeg.exe`, `ffprobe.exe`
- License: GNU General Public License version 3; see `FFMPEG_LICENSE.txt`
- Upstream build notes: `FFMPEG_BUILD_README.txt`
- FFmpeg source and license information: <https://ffmpeg.org/legal.html> and <https://ffmpeg.org/download.html>

These binaries are unmodified copies from the archive above. They are included so
CutReady can sample local video without asking the user to install FFmpeg separately.
If you prefer a system installation, set `CUTREADY_FFMPEG` and `CUTREADY_FFPROBE` to its
executables; no Python package depends on this bundled build.
