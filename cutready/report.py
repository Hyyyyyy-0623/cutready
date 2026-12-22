from __future__ import annotations

import csv
import html
from pathlib import Path
from typing import Any

from .util import atomic_write_text


STATUS_LABELS = {
    "ready": "可改名",
    "review": "待确认",
    "conflict": "冲突/超限",
    "error": "分析失败",
    "not_analyzed": "未分析",
    "already_managed": "已由本工具命名",
}

CSV_FIELDS = [
    "status",
    "status_label",
    "source",
    "target",
    "confidence",
    "sequence",
    "scene",
    "subject",
    "action",
    "shot_size",
    "tone",
    "angle",
    "movement",
    "tags",
    "notes",
    "warnings",
    "reason",
    "duration",
    "resolution",
    "cached",
    "model",
]


def _csv_row(item: dict[str, Any]) -> dict[str, Any]:
    analysis = item.get("analysis") or {}
    media = item.get("media") or {}
    width = media.get("width")
    height = media.get("height")
    return {
        "status": item.get("status", ""),
        "status_label": STATUS_LABELS.get(item.get("status", ""), item.get("status", "")),
        "source": item.get("source", ""),
        "target": item.get("target") or "",
        "confidence": item.get("confidence", ""),
        "sequence": item.get("sequence", ""),
        "scene": analysis.get("scene", ""),
        "subject": analysis.get("subject", ""),
        "action": analysis.get("action", ""),
        "shot_size": analysis.get("shot_size", ""),
        "tone": analysis.get("tone", ""),
        "angle": analysis.get("angle", ""),
        "movement": analysis.get("movement", ""),
        "tags": " | ".join(analysis.get("tags") or []),
        "notes": analysis.get("notes", ""),
        "warnings": " | ".join(item.get("warnings") or []),
        "reason": item.get("reason", ""),
        "duration": media.get("duration", ""),
        "resolution": f"{width}x{height}" if width and height else "",
        "cached": item.get("cached", ""),
        "model": item.get("model", ""),
    }


def _write_csv(plan: dict[str, Any], path: Path) -> None:
    from io import StringIO

    buffer = StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=CSV_FIELDS)
    writer.writeheader()
    for item in plan.get("items", []):
        writer.writerow(_csv_row(item))
    atomic_write_text(path, "\ufeff" + buffer.getvalue())


def _badge(status: str) -> str:
    label = STATUS_LABELS.get(status, status)
    return f'<span class="badge badge-{html.escape(status)}">{html.escape(label)}</span>'


def _card(item: dict[str, Any]) -> str:
    esc = lambda value: html.escape(str(value or ""))  # noqa: E731
    status = item.get("status", "")
    analysis = item.get("analysis") or {}
    media = item.get("media") or {}
    new_name = item.get("new_name") or "—"
    target = item.get("target") or ""
    preview = item.get("preview")
    confidence = item.get("confidence")
    warnings = item.get("warnings") or []

    preview_html = ""
    if preview:
        preview_html = (
            f'<a class="preview" href="{esc(preview)}" target="_blank" rel="noopener">'
            f'<img src="{esc(preview)}" alt="素材抽帧联系表" loading="lazy"></a>'
        )
    else:
        preview_html = '<div class="preview preview-empty">无预览</div>'

    chips = [_badge(status)]
    if confidence is not None:
        chips.append(f'<span class="chip">置信度 {float(confidence):.0%}</span>')
    if media.get("duration"):
        chips.append(f'<span class="chip">{float(media["duration"]):.1f}s</span>')
    if media.get("width") and media.get("height"):
        chips.append(f'<span class="chip">{int(media["width"])}×{int(media["height"])}</span>')
    if item.get("cached"):
        chips.append('<span class="chip chip-muted">使用分析缓存</span>')

    semantic = ""
    if analysis:
        labels = [
            analysis.get("scene"),
            analysis.get("subject"),
            analysis.get("action"),
            analysis.get("shot_size"),
            analysis.get("angle"),
            analysis.get("movement"),
        ]
        semantic = " · ".join(esc(label) for label in labels if label)
    tags_html = ""
    if analysis.get("tags"):
        tags_html = '<div class="tags">' + "".join(
            f"<span>{esc(tag)}</span>" for tag in analysis.get("tags", [])
        ) + "</div>"
    warning_html = ""
    if warnings or item.get("reason"):
        entries = list(warnings)
        if item.get("reason") and item["reason"] not in entries:
            entries.append(item["reason"])
        warning_html = '<div class="notice">' + "".join(f"<p>{esc(entry)}</p>" for entry in entries) + "</div>"
    notes_html = f'<p class="notes">{esc(analysis.get("notes"))}</p>' if analysis.get("notes") else ""

    return f"""
    <article class="card status-{esc(status)}">
      {preview_html}
      <div class="content">
        <div class="chips">{''.join(chips)}</div>
        <div class="names">
          <div class="old"><span>原文件</span><code>{esc(item.get('source'))}</code></div>
          <div class="arrow">→</div>
          <div class="new"><span>新文件</span><code>{esc(new_name)}</code></div>
        </div>
        {f'<div class="semantic">{semantic}</div>' if semantic else ''}
        {tags_html}
        {notes_html}
        {warning_html}
        {f'<div class="target">目标相对路径：<code>{esc(target)}</code></div>' if target else ''}
      </div>
    </article>"""


HTML_STYLE = """
:root {
  --bg: #f3f0e9; --paper: #fffdf8; --ink: #1d211f; --muted: #666c66;
  --line: #d8d2c6; --accent: #c9482c; --teal: #167064; --amber: #9b6208;
  --red: #ad2c24; --shadow: 0 8px 28px rgba(44, 37, 24, .07);
}
* { box-sizing: border-box; }
html { color-scheme: light; }
body { margin: 0; background: var(--bg); color: var(--ink);
  font-family: "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; line-height: 1.55; }
.shell { width: min(1400px, calc(100% - 40px)); margin: 0 auto; padding: 42px 0 72px; }
.hero { border-top: 6px solid var(--ink); padding-top: 22px; display: flex; gap: 24px;
  align-items: flex-end; justify-content: space-between; flex-wrap: wrap; }
.eyebrow { letter-spacing: .18em; font-size: 12px; font-weight: 800; color: var(--accent); }
h1 { font-family: Georgia, "Songti SC", "SimSun", serif; font-weight: 600; font-size: clamp(32px, 4.5vw, 58px);
  letter-spacing: -.03em; line-height: 1.05; margin: 8px 0 10px; }
.sub { color: var(--muted); max-width: 660px; margin: 0; font-size: 14px; }
.rule { height: 1px; background: var(--line); margin: 26px 0; }
.meta { display: grid; grid-template-columns: 1fr auto; gap: 10px 20px; font-size: 13px; }
.meta dt { color: var(--muted); }
.meta dd { margin: 0; min-width: 0; overflow-wrap: anywhere; }
code { font-family: "Cascadia Code", Consolas, "SFMono-Regular", monospace; font-size: .92em; }
.stats { display: grid; grid-template-columns: repeat(6, minmax(105px, 1fr)); gap: 10px; margin: 24px 0; }
.stat { background: var(--paper); border: 1px solid var(--line); padding: 14px 16px; border-radius: 10px; }
.stat b { display: block; font: 600 28px/1.1 Georgia, serif; }
.stat span { color: var(--muted); font-size: 12px; }
.guide { background: var(--ink); color: #f8f3e9; border-radius: 12px; padding: 18px 22px; display: flex;
  gap: 16px; justify-content: space-between; align-items: center; flex-wrap: wrap; }
.guide p { margin: 0; font-size: 14px; max-width: 760px; }
.guide code { background: rgba(255,255,255,.12); padding: 5px 8px; border-radius: 5px;
  display: inline-block; overflow-wrap: anywhere; }
.section-head { display: flex; align-items: baseline; gap: 12px; margin: 34px 0 14px; }
.section-head h2 { margin: 0; font: 600 27px/1.2 Georgia, "Songti SC", serif; }
.section-head span { color: var(--muted); font-size: 13px; }
.cards { display: grid; gap: 14px; }
.card { background: var(--paper); border: 1px solid var(--line); border-left: 5px solid var(--line);
  border-radius: 12px; overflow: hidden; display: grid; grid-template-columns: 290px minmax(0, 1fr);
  box-shadow: var(--shadow); }
.card.status-ready { border-left-color: var(--teal); }
.card.status-review { border-left-color: var(--amber); }
.card.status-conflict, .card.status-error { border-left-color: var(--red); }
.preview { display: block; background: #111; aspect-ratio: 16 / 10; align-self: start; }
.preview img { display: block; width: 100%; height: 100%; object-fit: contain; }
.preview-empty { color: #aaa; display: grid; place-items: center; font-size: 12px; }
.content { min-width: 0; padding: 17px 20px 18px; }
.chips { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 12px; }
.badge, .chip { border: 1px solid var(--line); border-radius: 999px; padding: 2px 9px; font-size: 11px; font-weight: 650; }
.badge-ready { color: var(--teal); border-color: #9bc5bd; background: #edf8f5; }
.badge-review { color: var(--amber); border-color: #e6c58b; background: #fff8e8; }
.badge-conflict, .badge-error { color: var(--red); border-color: #e4aaa5; background: #fff1ef; }
.chip { color: var(--muted); background: #f6f2e9; }
.names { display: grid; gap: 5px; }
.names > div { min-width: 0; }
.names span { display: inline-block; min-width: 54px; font-size: 11px; color: var(--muted); vertical-align: 1px; }
.names code { white-space: normal; overflow-wrap: anywhere; }
.old code { color: var(--muted); }
.new code { font-weight: 700; font-size: 15px; }
.arrow { color: var(--accent); font-size: 17px; line-height: 1; padding-left: 54px; }
.semantic { margin-top: 12px; font-size: 14px; font-weight: 650; }
.tags { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 9px; }
.tags span { padding: 2px 8px; background: #efeae0; border-radius: 4px; font-size: 11px; color: #4e514c; }
.notes { color: #444842; font-size: 13px; margin: 10px 0 0; }
.notice { margin-top: 10px; border-left: 3px solid var(--amber); background: #fff7e5; padding: 7px 11px; border-radius: 3px; }
.notice p { margin: 0; font-size: 12px; color: #6b4b13; }
.target { color: var(--muted); font-size: 11px; margin-top: 9px; overflow-wrap: anywhere; }
.managed { margin-top: 32px; border: 1px solid var(--line); border-radius: 10px; background: rgba(255,253,248,.55); padding: 15px 18px; }
.managed summary { cursor: pointer; font-weight: 650; }
.managed li { margin: 7px 0; color: var(--muted); overflow-wrap: anywhere; font-size: 12px; }
.footer { margin-top: 34px; padding-top: 16px; border-top: 1px solid var(--line); color: var(--muted); font-size: 12px; }
@media (max-width: 900px) {
  .stats { grid-template-columns: repeat(3, 1fr); }
  .card { grid-template-columns: 1fr; }
  .preview img { max-height: none; }
}
@media (max-width: 540px) {
  .shell { width: calc(100% - 24px); padding-top: 24px; }
  .stats { grid-template-columns: repeat(2, 1fr); }
  .section-head { flex-wrap: wrap; }
}
"""


def _write_html(plan: dict[str, Any], path: Path) -> None:
    esc = lambda value: html.escape(str(value or ""))  # noqa: E731
    items = plan.get("items", [])
    managed = [item for item in items if item.get("status") == "already_managed"]
    active = [item for item in items if item.get("status") != "already_managed"]
    ordered = sorted(
        active,
        key=lambda item: (
            {"ready": 0, "review": 1, "conflict": 2, "error": 3, "not_analyzed": 4}.get(item.get("status"), 5),
            item.get("item_id", ""),
        ),
    )
    summary = plan.get("summary", {})
    stats = [
        ("ready", "可改名"),
        ("review", "待确认"),
        ("conflict", "冲突/超限"),
        ("error", "分析失败"),
        ("not_analyzed", "未分析"),
        ("already_managed", "已处理跳过"),
    ]
    stats_html = "".join(
        f'<div class="stat"><b>{int(summary.get(key, 0))}</b><span>{label}</span></div>'
        for key, label in stats
    )
    cards_html = "\n".join(_card(item) for item in ordered)
    if not cards_html:
        cards_html = '<p class="sub">本次没有待处理的新素材。</p>'
    managed_html = ""
    if managed:
        managed_items = "".join(f"<li><code>{esc(item.get('source'))}</code></li>" for item in managed)
        managed_html = (
            f'<details class="managed"><summary>已由本工具命名、本次自动跳过：{len(managed)} 个</summary>'
            f"<ul>{managed_items}</ul></details>"
        )
    plan_path = str(path.parent / "plan.json")
    fatal_html = ""
    if plan.get("fatal_error"):
        fatal_html = f'<div class="notice"><p><strong>分析已中止：</strong>{esc(plan["fatal_error"])}</p></div>'
    html_text = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>素材命名预演 · {esc(Path(plan.get('root', '')).name)}</title>
<style>{HTML_STYLE}</style>
</head>
<body>
<main class="shell">
  <header class="hero">
    <div>
      <div class="eyebrow">剪前 CutReady / REVIEW SHEET</div>
      <h1>素材命名预演</h1>
      <p class="sub">这是只读的命名计划。请先核对画面概括、冲突项与置信度；该页面不会自动修改任何文件。</p>
    </div>
    <div class="sub">预演时间<br><code>{esc(plan.get('created_at', ''))}</code></div>
  </header>
  <div class="rule"></div>
  <dl class="meta">
    <dt>素材根目录</dt><dd><code>{esc(plan.get('root'))}</code></dd>
    <dt>命名模板</dt><dd><code>{esc(plan.get('options', {}).get('template'))}</code></dd>
    <dt>项目前缀 / 模型</dt><dd><code>{esc(plan.get('options', {}).get('project'))}</code> · {esc(plan.get('options', {}).get('model'))}</dd>
  </dl>
  {fatal_html}
  <section class="stats">{stats_html}</section>
  <div class="guide">
    <p><strong>下一步：</strong>确认无误后，在终端执行下面的命令才会改名。只处理状态为“可改名”的条目；每个改名操作都会写入可撤销日志。</p>
    <code>cutready apply &quot;{esc(plan_path)}&quot;</code>
  </div>
  <div class="section-head"><h2>待处理素材</h2><span>{len(ordered)} 项 · 按状态和文件顺序排列</span></div>
  <section class="cards">{cards_html}</section>
  {managed_html}
  <footer class="footer">
    本报告由剪前 CutReady 生成。预览图来自每个视频均匀抽取的联系表；名称是便于检索的视觉概括，不是场记单，也不代表真实场次、镜号、条数或机位编号。
  </footer>
</main>
</body>
</html>
"""
    atomic_write_text(path, html_text)


def write_reports(plan: dict[str, Any], plan_dir: Path) -> None:
    _write_csv(plan, plan_dir / "review.csv")
    _write_html(plan, plan_dir / "review.html")
