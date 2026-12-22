from __future__ import annotations

import csv
import html
import os
import subprocess
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import Any

from .media import (
    CELL_HEIGHT,
    CELL_WIDTH,
    GRID_COLUMNS,
    GRID_MARGIN,
    GRID_PADDING,
    find_media_tools,
    grid_capacity,
)
from .util import atomic_write_text, read_json


STATUS_LABELS = {
    "ready": "已改名",
    "review": "待确认 · 未改名",
    "already_managed": "已完成",
    "conflict": "冲突 · 未改名",
    "error": "分析失败",
    "not_analyzed": "未分析",
}


def _plan_is_applied(plan: dict[str, Any]) -> bool:
    state = plan.get("state_dir")
    run_id = plan.get("run_id")
    if not state or not run_id:
        return False
    journal = Path(str(state)) / "journals" / f"apply-{run_id}.json"
    if not journal.is_file():
        return False
    try:
        return read_json(journal).get("status") == "completed"
    except (OSError, ValueError):
        return False


def _effective_items(plan: dict[str, Any], analyses: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not analyses:
        return [dict(item) for item in plan.get("items", [])]
    result: list[dict[str, Any]] = []
    for item in plan.get("items", []):
        copy = dict(item)
        key = item.get("media_key")
        if key in analyses and isinstance(analyses[key], dict):
            copy["analysis"] = analyses[key]
        result.append(copy)
    return result


def _directory_uri(path: Path) -> str:
    uri = path.resolve().as_uri()
    return uri.rstrip("/") + "/"


def _excel_hyperlink(url: str, label: str) -> str:
    """Return an Excel/WPS-compatible clickable filename cell."""
    if not url:
        return label
    quote = lambda value: str(value).replace('"', '""')  # noqa: E731
    return f'=HYPERLINK("{quote(url)}","{quote(label)}")'


def _make_thumbnail(
    sheet_path: Path, thumb_path: Path, capacity: int, ffmpeg_path: str
) -> bool:
    """Crop one middle cell from a 3-column contact sheet into a small table thumb."""
    rows = max(1, int(capacity) // GRID_COLUMNS)
    row = rows // 2
    col = GRID_COLUMNS // 2
    x = GRID_MARGIN + col * (CELL_WIDTH + GRID_PADDING)
    y = GRID_MARGIN + row * (CELL_HEIGHT + GRID_PADDING)
    cmd = [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(sheet_path),
        "-vf",
        f"crop={CELL_WIDTH}:{CELL_HEIGHT}:{x}:{y},scale=360:-2",
        "-frames:v",
        "1",
        "-q:v",
        "4",
        str(thumb_path),
    ]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        result = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
            check=False,
            creationflags=flags,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and thumb_path.is_file() and thumb_path.stat().st_size > 0


def _prepare_rows(
    plan: dict[str, Any],
    plan_dir: Path,
    items: list[dict[str, Any]],
    applied: bool,
    ffmpeg_path: str | None,
) -> tuple[list[dict[str, Any]], int]:
    thumbs_dir = plan_dir / "thumbs"
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    options = plan.get("options") or {}
    capacity = int(options.get("grid_cells") or grid_capacity(int(options.get("sample_count") or 9)))
    root_path = Path(str(plan.get("root") or ""))
    rows: list[dict[str, Any]] = []
    made = 0
    for index, item in enumerate(items, start=1):
        analysis = item.get("analysis") or {}
        source_rel = str(item.get("source") or "")
        source_name = Path(source_rel).name
        target_rel = str(item.get("target") or source_rel)
        status = str(item.get("status") or "")
        is_renamed = applied and status in {"ready", "already_managed"}
        current_name = Path(target_rel).name if is_renamed else source_name
        source_abs = (root_path / source_rel).resolve()
        current_abs = (root_path / target_rel).resolve() if is_renamed else source_abs
        source_file = source_abs if source_abs.is_file() else (current_abs if current_abs.is_file() else None)
        current_file = current_abs if current_abs.is_file() else None
        source_url = source_file.as_uri() if source_file else ""
        current_url = current_file.as_uri() if current_file else ""
        source_fallback = bool(source_file and source_file != source_abs)
        preview_rel = item.get("preview")
        preview_path = (plan_dir / preview_rel) if preview_rel else None
        thumb_rel = ""
        if preview_path is not None and preview_path.is_file() and ffmpeg_path:
            thumb_path = thumbs_dir / f"{index:03d}.jpg"
            if _make_thumbnail(preview_path, thumb_path, capacity, ffmpeg_path):
                thumb_rel = f"thumbs/{index:03d}.jpg"
                made += 1
            else:
                thumb_rel = str(preview_rel).replace("\\", "/")
        elif preview_path is not None and preview_path.is_file():
            thumb_rel = str(preview_rel).replace("\\", "/")

        if status == "already_managed":
            badge = "已完成"
        elif not applied:
            badge = "尚未执行"
        else:
            badge = STATUS_LABELS.get(status, status or "—")
        bucket = "renamed" if is_renamed else "pending"
        rows.append(
            {
                "index": index,
                "source_rel": source_rel,
                "source_name": source_name,
                "current_name": current_name,
                "target_name": item.get("new_name") or current_name,
                "source_url": source_url,
                "current_url": current_url,
                "source_link_fallback": source_fallback,
                "thumb": thumb_rel,
                "preview": str(preview_rel or "").replace("\\", "/"),
                "shot_size": str(analysis.get("shot_size") or "—"),
                "tone": str(analysis.get("tone") or "—"),
                "scene": str(analysis.get("scene") or ""),
                "subject": str(analysis.get("subject") or ""),
                "action": str(analysis.get("action") or ""),
                "notes": str(analysis.get("notes") or ""),
                "badge": badge,
                "status": status,
                "bucket": bucket,
            }
        )
    return rows, made


MATERIALS_STYLE = """
:root {
  --bg: #f2eee6; --paper: #fffdf8; --ink: #1d211f; --muted: #69706a;
  --line: #ded8cb; --accent: #c9482c; --teal: #146b5f; --amber: #945d0a;
  --soft: #f7f4ec; --shadow: 0 12px 36px rgba(44, 37, 24, .08);
}
* { box-sizing: border-box; }
html { color-scheme: light; }
body {
  margin: 0; background: var(--bg); color: var(--ink);
  font-family: "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  line-height: 1.5; -webkit-font-smoothing: antialiased;
}
button, input { font: inherit; }
.shell { width: min(1480px, calc(100% - 48px)); margin: 0 auto; padding: 36px 0 64px; }
.top { display: flex; justify-content: space-between; gap: 28px; align-items: flex-end; flex-wrap: wrap;
  border-top: 5px solid var(--ink); padding-top: 20px; }
.brand { color: var(--accent); font-size: 12px; font-weight: 800; letter-spacing: .16em; }
h1 { margin: 4px 0 4px; font: 600 clamp(34px, 4.2vw, 58px)/1.05 Georgia, "Songti SC", "SimSun", serif;
  letter-spacing: -.035em; }
.title-row { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; margin: 4px 0; }
.title-row h1 { margin: 0; }
.folder-button { display: inline-flex; align-items: center; gap: 7px; padding: 8px 12px; border-radius: 8px;
  background: var(--accent); color: #fffaf0; text-decoration: none; font-size: 12px; font-weight: 750;
  white-space: nowrap; box-shadow: 0 4px 12px rgba(201, 72, 44, .22); }
.folder-button:hover { background: #a93922; }
.folder-button:focus-visible { outline: 3px solid rgba(201, 72, 44, .3); outline-offset: 2px; }
.folder-button svg { width: 15px; height: 15px; flex: none; }
.sub { margin: 0; color: var(--muted); font-size: 13px; overflow-wrap: anywhere; }
.stats { display: flex; gap: 10px; flex-wrap: wrap; }
.stat { min-width: 104px; padding: 12px 16px; background: var(--paper); border: 1px solid var(--line);
  border-radius: 10px; }
.stat b { display: block; font: 600 28px/1.1 Georgia, serif; }
.stat span { display: block; color: var(--muted); font-size: 11px; margin-top: 3px; }
.stat.renamed b { color: var(--teal); }
.stat.pending b { color: var(--amber); }
.toolbar { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin: 24px 0 12px;
  flex-wrap: wrap; }
.filters { display: flex; gap: 6px; flex-wrap: wrap; }
.filter { border: 1px solid var(--line); border-radius: 999px; background: var(--paper); color: var(--muted);
  padding: 7px 13px; cursor: pointer; font-size: 12px; font-weight: 650; }
.filter:hover { color: var(--ink); border-color: #b9b2a5; }
.filter[aria-pressed="true"] { background: var(--ink); border-color: var(--ink); color: #fffaf0; }
.tools { display: flex; gap: 10px; align-items: center; flex: 1; justify-content: flex-end; min-width: 270px; }
.search { width: min(360px, 100%); display: block; flex: 1 1 220px; max-width: 360px; }
.search input { width: 100%; border: 1px solid var(--line); border-radius: 9px; padding: 8px 12px;
  background: var(--paper); color: var(--ink); outline: none; }
.search input:focus { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(201, 72, 44, .12); }
.csv-link { color: var(--accent); font-size: 12px; font-weight: 700; text-decoration: none; white-space: nowrap; }
.csv-link:hover { text-decoration: underline; }
.table-shell { background: var(--paper); border: 1px solid var(--line); border-radius: 12px;
  box-shadow: var(--shadow); overflow: hidden; }
.table-scroll { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; table-layout: fixed; }
col.num { width: 42px; } col.shot { width: 174px; } col.src { width: 23%; } col.cur { width: 31%; }
col.size { width: 86px; } col.tone { width: 138px; }
thead th { position: sticky; top: 0; z-index: 2; background: #f7f3e9; color: var(--muted);
  border-bottom: 1px solid var(--line); padding: 10px 12px; text-align: left; font-size: 11px;
  letter-spacing: .04em; font-weight: 750; }
thead th.num { text-align: center; }
tbody td { border-bottom: 1px solid #ece7dc; padding: 10px 12px; vertical-align: middle; font-size: 12px; }
tbody tr:last-child td { border-bottom: 0; }
tbody tr:hover td { background: #fbf8f1; }
td.num { color: var(--muted); text-align: center; font-variant-numeric: tabular-nums; font-size: 11px; }
td.shot img { display: block; width: 150px; height: 84px; object-fit: cover; border-radius: 5px;
  background: #151815; border: 1px solid #d6d0c2; }
td.shot a { display: block; width: 150px; }
.no-shot { display: grid; place-items: center; width: 150px; height: 84px; color: #9a9589; font-size: 11px;
  background: #eae5d9; border-radius: 5px; }
td .file { display: block; overflow-wrap: anywhere; word-break: break-word; line-height: 1.45; max-width: 100%; }
td .source-file { color: #424741; font-size: 11px; }
td .current-file { font-weight: 700; }
.file-link { font-family: "Cascadia Code", Consolas, "SFMono-Regular", monospace; text-decoration: none;
  border-bottom: 1px dotted #c9c2b4; color: inherit; }
.file-link:hover, .file-link:focus-visible { color: var(--accent); border-bottom-color: currentColor; outline: none; }
.file-link::after { content: " ↗"; color: var(--muted); font-size: .82em; }
.badge { display: inline-block; margin-top: 5px; padding: 1px 7px; border-radius: 999px; font-size: 10px;
  border: 1px solid var(--line); color: var(--muted); background: var(--soft); }
.badge-renamed { color: var(--teal); background: #e9f5f1; border-color: #afcfc7; }
.badge-review { color: var(--amber); background: #fff6e4; border-color: #e5c78e; }
.value { display: inline-block; font-size: 12px; font-weight: 650; line-height: 1.4; color: #333933;
  background: #f0ede5; border-radius: 5px; padding: 3px 7px; overflow-wrap: anywhere; }
.value.tone { color: #70441c; background: #f6eadb; }
.empty { text-align: center; color: var(--muted); padding: 42px 16px; margin: 0; }
tr[hidden] { display: none; }
.foot { display: flex; justify-content: space-between; gap: 16px; flex-wrap: wrap; color: var(--muted);
  font-size: 11px; margin-top: 14px; line-height: 1.6; }
.foot p { margin: 0; }
code { font-family: "Cascadia Code", Consolas, "SFMono-Regular", monospace; font-size: .94em; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden;
  clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0; }
@media (max-width: 900px) {
  .shell { width: calc(100% - 24px); padding-top: 20px; }
  .top { align-items: flex-start; }
  .stats { width: 100%; }
  .stats { gap: 8px; flex-wrap: nowrap; }
  .stat { flex: 1; min-width: 0; padding: 10px 12px; }
  .stat b { font-size: 24px; }
  .tools { justify-content: flex-start; flex-basis: 100%; flex-wrap: wrap; }
  .search { flex: 1 1 200px; max-width: none; }
  .table-shell { border-radius: 9px; box-shadow: none; max-width: 100%; overflow: hidden; }
  .table-scroll { overflow: visible; }
  table, tbody, tr, td { display: block; width: 100%; }
  colgroup, thead { display: none; }
  tbody tr { display: grid; grid-template-columns: 122px minmax(0, 1fr); column-gap: 12px; row-gap: 4px;
    padding: 14px; border-bottom: 1px solid var(--line); }
  tbody tr:last-child { border-bottom: 0; }
  tbody td { border: 0; padding: 0; min-width: 0; }
  td.num { display: none; }
  td.shot { grid-column: 1; grid-row: 1 / span 4; align-self: start; }
  td.shot a, td.shot img, .no-shot { width: 122px; height: 69px; }
  td.source, td.current, td.size-cell, td.tone-cell { grid-column: 2; min-width: 0; max-width: 100%; overflow-wrap: anywhere; }
  td.source .file, td.current .file { word-break: break-all; overflow-wrap: anywhere; }
  td.source::before, td.current::before, td.size-cell::before, td.tone-cell::before {
    display: block; content: attr(data-label); color: var(--muted); font-size: 10px; font-weight: 650;
    margin-bottom: 1px;
  }
  tbody tr:hover td { background: transparent; }
  td .source-file { font-size: 11px; }
}
@media (prefers-reduced-motion: no-preference) {
  tbody tr { transition: background .16s ease; }
}
"""


MATERIALS_SCRIPT = """
(() => {
  const rows = Array.from(document.querySelectorAll('#materials tbody tr'));
  const buttons = Array.from(document.querySelectorAll('[data-filter]'));
  const input = document.getElementById('search');
  const empty = document.getElementById('empty');
  const visible = document.getElementById('visible-count');
  let active = 'all';
  function apply() {
    const q = (input.value || '').trim().toLowerCase();
    let shown = 0;
    rows.forEach((row) => {
      const statusOk = active === 'all' || row.dataset.status === active;
      const queryOk = !q || (row.dataset.search || '').includes(q);
      const show = statusOk && queryOk;
      row.hidden = !show;
      if (show) shown += 1;
    });
    visible.textContent = String(shown);
    empty.hidden = shown !== 0;
  }
  buttons.forEach((button) => {
    button.addEventListener('click', () => {
      active = button.dataset.filter;
      buttons.forEach((b) => b.setAttribute('aria-pressed', b === button ? 'true' : 'false'));
      apply();
    });
  });
  input.addEventListener('input', apply);
  apply();
})();
"""


def _write_materials_csv(rows: list[dict[str, Any]], path: Path) -> None:
    fields = [
        "status",
        "source_filename",
        "current_filename",
        "proposed_filename",
        "shot_size",
        "tone",
        "confidence",
        "preview",
        "notes",
        "source_filename_plain",
        "current_filename_plain",
        "source_url",
        "current_url",
        "preview_url",
    ]
    buffer = StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    for row in rows:
        writer.writerow(
            {
                "status": row["badge"],
                "source_filename": _excel_hyperlink(row["source_url"], row["source_name"]),
                "current_filename": _excel_hyperlink(row["current_url"], row["current_name"]),
                "proposed_filename": row["target_name"],
                "shot_size": row["shot_size"],
                "tone": row["tone"],
                "confidence": row.get("confidence", ""),
                "preview": row["preview"],
                "notes": row["notes"],
                "source_filename_plain": row["source_name"],
                "current_filename_plain": row["current_name"],
                "source_url": row["source_url"],
                "current_url": row["current_url"],
                "preview_url": row.get("preview_url", ""),
            }
        )
    atomic_write_text(path, "\ufeff" + buffer.getvalue())


def _write_materials_html(
    plan: dict[str, Any],
    rows: list[dict[str, Any]],
    path: Path,
    applied: bool,
    generated_at: str,
) -> None:
    esc = lambda value: html.escape(str(value or ""), quote=True)  # noqa: E731
    total = len(rows)
    renamed = sum(1 for row in rows if row["bucket"] == "renamed")
    pending = sum(1 for row in rows if row["bucket"] == "pending")
    ready_plan = sum(1 for row in rows if row["status"] in {"ready", "already_managed"})
    stats = (
        f'<div class="stat"><b>{total}</b><span>素材总数</span></div>'
        f'<div class="stat renamed"><b>{renamed}</b><span>已改名</span></div>'
        f'<div class="stat pending"><b>{pending}</b><span>{"待确认" if applied else "尚未执行"}</span></div>'
    )
    if not applied:
        stats = (
            f'<div class="stat"><b>{total}</b><span>素材总数</span></div>'
            f'<div class="stat"><b>{ready_plan}</b><span>计划可改名</span></div>'
            f'<div class="stat pending"><b>—</b><span>尚未执行</span></div>'
        )
    rows_html: list[str] = []
    for row in rows:
        if row["thumb"]:
            shot = (
                f'<a href="{esc(row["preview"])}" title="打开完整联系表">'
                f'<img src="{esc(row["thumb"])}" alt="{esc(row["source_name"])} 的截取画面" loading="lazy"></a>'
            )
        else:
            shot = '<div class="no-shot">无画面</div>'
        search = " ".join(
            [
                row["source_name"],
                row["current_name"],
                row["target_name"],
                row["shot_size"],
                row["tone"],
                row["scene"],
                row["subject"],
                row["action"],
                row["notes"],
            ]
        ).lower()
        tone_value = row["tone"] if row["tone"] and row["tone"] != "—" else "—"
        source_title = (
            f"原文件名已改，打开现文件：{row['current_name']}"
            if row["source_link_fallback"]
            else f"打开源文件：{row['source_rel']}"
        )
        if row["source_url"]:
            source_file_html = (
                f'<a class="file file-link source-file" href="{esc(row["source_url"])}" '
                f'title="{esc(source_title)}">{esc(row["source_name"])}</a>'
            )
        else:
            source_file_html = f'<code class="file source-file">{esc(row["source_name"])}</code>'
        if row["current_url"]:
            current_file_html = (
                f'<a class="file file-link current-file" href="{esc(row["current_url"])}" '
                f'title="打开现文件：{esc(row["current_name"])}">{esc(row["current_name"])}</a>'
            )
        else:
            current_file_html = f'<code class="file current-file">{esc(row["current_name"])}</code>'
        rows_html.append(
            f'<tr data-status="{esc(row["bucket"])}" data-search="{esc(search)}">'
            f'<td class="num">{row["index"]:02d}</td>'
            f'<td class="shot">{shot}</td>'
            f'<td class="source" data-label="源文件名">{source_file_html}</td>'
            f'<td class="current" data-label="现文件名">{current_file_html}'
            f'<br><span class="badge badge-{esc(row["bucket"])}">{esc(row["badge"])}</span></td>'
            f'<td class="size-cell" data-label="景别"><span class="value">{esc(row["shot_size"])}</span></td>'
            f'<td class="tone-cell" data-label="影调"><span class="value tone">{esc(tone_value)}</span></td>'
            f"</tr>"
        )
    root_name = Path(str(plan.get("root") or "")).name
    root_path = Path(str(plan.get("root") or ""))
    folder_url = _directory_uri(root_path) if str(root_path) else ""
    folder_button = (
        f'<a class="folder-button" href="{esc(folder_url)}" '
        f'title="打开素材文件夹：{esc(str(root_path))}">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>'
        "打开素材文件夹</a>"
    ) if folder_url else ""
    status_line = "执行完成" if applied else "预演 / 尚未执行"
    doc = (
        "<!doctype html>\n"
        '<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>素材表 · {esc(root_name)}</title>\n"
        f"<style>{MATERIALS_STYLE}</style>\n</head>\n<body>\n<main class=\"shell\">\n"
        '<header class="top">\n<div>\n'
        '<div class="brand">剪前 CutReady</div>\n'
        f'<div class="title-row"><h1>素材表</h1>{folder_button}</div>\n'
        f'<p class="sub">{esc(root_name)} · {esc(status_line)} · {esc(generated_at)}</p>\n'
        f"</div>\n<div class=\"stats\">{stats}</div>\n</header>\n"
        '<div class="toolbar">\n<div class="filters" role="group" aria-label="按状态筛选">\n'
        f'<button class="filter" data-filter="all" aria-pressed="true">全部 {total}</button>\n'
        f'<button class="filter" data-filter="renamed" aria-pressed="false">已改名 {renamed}</button>\n'
        f'<button class="filter" data-filter="pending" aria-pressed="false">待确认 {pending if applied else total}</button>\n'
        "</div>\n"
        '<div class="tools">\n'
        f'<label class="search"><span class="sr-only">搜索素材</span>'
        '<input id="search" type="search" placeholder="搜索文件名、景别、影调…" autocomplete="off"></label>\n'
        '<a class="csv-link" href="materials.csv">下载 CSV ↓</a>\n'
        "</div>\n</div>\n"
        '<div class="table-shell">\n<div class="table-scroll">\n'
        '<table id="materials">\n'
        '<caption class="sr-only">素材文件对照表，包含源文件名、现文件名、截取画面、景别和影调</caption>\n'
        '<colgroup><col class="num"><col class="shot"><col class="src"><col class="cur"><col class="size"><col class="tone"></colgroup>\n'
        '<thead><tr><th class="num">#</th><th>截取画面</th><th>源文件名</th><th>现文件名</th><th>景别</th><th>影调</th></tr></thead>\n'
        "<tbody>\n" + "\n".join(rows_html) + "\n</tbody>\n</table>\n</div>\n"
        f'<p class="empty" id="empty" hidden>没有匹配的素材。</p>\n</div>\n'
        '<footer class="foot">\n'
        '<p>点击文件名可打开文件，点击截取画面可打开完整联系表；它们会在当前标签页打开，用浏览器“后退”返回素材表。<br>“打开素材文件夹”会在当前标签页打开本地目录索引。<br>影调由视觉识别生成，建议抽查。</p>\n'
        f'<p>当前显示 <strong id="visible-count">{total}</strong> 条 · 文件名对照 CSV：<a class="csv-link" href="materials.csv">materials.csv</a></p>\n'
        "</footer>\n</main>\n"
        f"<script>{MATERIALS_SCRIPT}</script>\n</body>\n</html>\n"
    )
    atomic_write_text(path, doc)


def write_materials_report(
    plan: dict[str, Any],
    plan_dir: str | Path,
    *,
    applied: bool | None = None,
    analyses: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Write the post-production material table (HTML + CSV + representative thumbs)."""
    out_dir = Path(plan_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if applied is None:
        applied = _plan_is_applied(plan)
    items = _effective_items(plan, analyses)
    ffmpeg_path, _, _ = find_media_tools()
    rows, made = _prepare_rows(plan, out_dir, items, applied, ffmpeg_path)
    for row, item in zip(rows, items):
        row["confidence"] = item.get("confidence", "")
        preview_path = (out_dir / row["preview"]).resolve() if row["preview"] else None
        row["preview_url"] = preview_path.as_uri() if preview_path and preview_path.is_file() else ""
    generated_at = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    html_path = out_dir / "materials.html"
    csv_path = out_dir / "materials.csv"
    _write_materials_html(plan, rows, html_path, applied, generated_at)
    _write_materials_csv(rows, csv_path)
    return {
        "html_path": str(html_path),
        "csv_path": str(csv_path),
        "thumbs": made,
        "applied": bool(applied),
        "counts": {
            "total": len(rows),
            "renamed": sum(1 for row in rows if row["bucket"] == "renamed"),
            "pending": sum(1 for row in rows if row["bucket"] == "pending"),
        },
    }
