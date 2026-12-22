from __future__ import annotations

import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__
from .ai import PROMPT_VERSION, FatalProviderError, ProviderError, VisionClient, build_prompt, validate_analysis
from .media import (
    VIDEO_EXTENSIONS,
    MediaError,
    extract_contact_sheet,
    file_modified_date,
    find_media_tools,
    grid_capacity,
    local_date_string,
    probe_video,
)
from .report import write_reports
from .util import (
    UserError,
    atomic_write_text,
    clean_field,
    clean_optional_field,
    natural_key,
    read_json,
    sha256_bytes,
    sha256_file,
    sha256_text,
    validate_new_filename,
    write_json,
)


def now_local_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def resolve_state_dir(root: Path, override: str | None) -> Path:
    if override:
        return Path(override).expanduser().resolve()
    return (root / ".cutready").resolve()


def empty_history() -> dict[str, Any]:
    return {"schema_version": 1, "entries": []}


def load_history(state_dir: Path) -> dict[str, Any]:
    path = state_dir / "history.json"
    if not path.exists():
        return empty_history()
    try:
        data = read_json(path)
    except (OSError, ValueError) as exc:
        raise UserError(f"无法读取改名历史 {path}：{exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise UserError(f"改名历史格式不正确：{path}")
    return data


def save_history(state_dir: Path, history: dict[str, Any]) -> None:
    write_json(state_dir / "history.json", history)


def prune_history(history: dict[str, Any], root: Path) -> dict[str, Any]:
    kept: list[dict[str, Any]] = []
    seen_targets: set[str] = set()
    for entry in history.get("entries", []):
        if not isinstance(entry, dict):
            continue
        target = entry.get("target")
        if not isinstance(target, str) or target in seen_targets:
            continue
        candidate = root / target
        if candidate.is_file():
            kept.append(entry)
            seen_targets.add(target)
    return {"schema_version": 1, "entries": kept}


def _iter_video_paths(root: Path, recursive: bool, state_dir: Path) -> list[tuple[str, Path]]:
    results: list[tuple[str, Path]] = []
    state_resolved = state_dir.resolve()
    if recursive:
        for current, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
            current_path = Path(current).resolve()
            dirnames[:] = [
                name
                for name in dirnames
                if name != ".cutready"
                and (current_path / name).resolve() != state_resolved
                and not (current_path / name).is_symlink()
            ]
            for filename in filenames:
                if filename.startswith("."):
                    continue
                path = Path(current) / filename
                if path.suffix.lower() not in VIDEO_EXTENSIONS or path.is_symlink():
                    continue
                if path.is_file():
                    results.append((path.relative_to(root).as_posix(), path))
    else:
        for path in root.iterdir():
            if path.name.startswith(".") or path.is_symlink() or not path.is_file():
                continue
            if path.suffix.lower() in VIDEO_EXTENSIONS:
                results.append((path.name, path))
    return results


def _sort_candidates(entries: list[tuple[str, Path]], sort_mode: str) -> list[tuple[str, Path]]:
    if sort_mode == "name":
        return sorted(entries, key=lambda pair: natural_key(pair[0]))
    if sort_mode == "modified":
        return sorted(entries, key=lambda pair: (pair[1].stat().st_mtime_ns, natural_key(pair[0])))
    return sorted(
        entries,
        key=lambda pair: (
            getattr(pair[1].stat(), "st_birthtime", pair[1].stat().st_ctime),
            natural_key(pair[0]),
        ),
    )


def _date_token(media: dict[str, Any], date_mode: str) -> str:
    if date_mode == "none":
        return ""
    if date_mode == "modified":
        return file_modified_date(int(media["mtime_ns"]))
    embedded = local_date_string(media.get("creation_time"))
    if embedded:
        return embedded
    if date_mode == "auto":
        return ""
    birthtime = media.get("birthtime_ns")
    if birthtime:
        return datetime.fromtimestamp(int(birthtime) / 1_000_000_000).astimezone().strftime("%Y%m%d")
    return file_modified_date(int(media["mtime_ns"]))


def _render_name(template: str, values: dict[str, str]) -> str:
    rendered = template.format_map(values)
    while "__" in rendered:
        rendered = rendered.replace("__", "_")
    while "--" in rendered:
        rendered = rendered.replace("--", "-")
    return rendered.strip(" ._-")


def _target_relative(source_rel: str, new_name: str) -> str:
    parent = Path(source_rel).parent
    return (parent / new_name).as_posix() if parent != Path(".") else new_name


def _build_values(
    options: dict[str, Any],
    analysis: dict[str, Any],
    media: dict[str, Any],
    source_rel: str,
    sequence: int,
) -> tuple[dict[str, str], list[str]]:
    warnings: list[str] = []
    date_token = _date_token(media, options["date_mode"])
    if not date_token and options["date_mode"] != "none" and "{date" in options["template"]:
        warnings.append("未能取得可靠日期，文件名中已省略日期字段")
    fps = media.get("fps")
    stem = Path(source_rel).stem
    values = {
        "project": clean_field(options["project"], fallback="project", limit=30),
        "date": date_token,
        "scene": clean_field(analysis.get("scene"), limit=16),
        "subject": clean_field(analysis.get("subject"), limit=18),
        "action": clean_field(analysis.get("action"), limit=20),
        "tone": clean_field(analysis.get("tone"), limit=16, fallback="未标注"),
        "shot": clean_field(analysis.get("shot_size"), limit=18),
        "angle": clean_field(analysis.get("angle"), limit=16),
        "movement": clean_field(analysis.get("movement"), limit=16),
        "seq": f"{sequence:04d}",
        "original_stem": clean_optional_field(stem, limit=40),
        "camera": clean_optional_field(media.get("camera"), limit=18),
        "width": str(media.get("width") or ""),
        "height": str(media.get("height") or ""),
        "fps": (f"{float(fps):g}p" if fps else ""),
        "duration": f"{float(media.get('duration') or 0):.1f}s",
    }
    return values, warnings


def _load_analysis_cache(path: Path, language: str) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        envelope = read_json(path)
        analysis = envelope.get("analysis") if isinstance(envelope, dict) else None
        if not isinstance(analysis, dict):
            return None
        required = {"scene", "subject", "action", "shot_size", "angle", "movement", "confidence"}
        if not required.issubset(analysis):
            return None
        if envelope.get("language") != language:
            return None
        return analysis
    except (OSError, ValueError):
        return None


def load_analyses_file(path: str | Path) -> tuple[dict[str, dict[str, Any]], str]:
    """Load agent-precomputed analyses keyed by the manifest's media_key."""
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise UserError(f"找不到分析文件：{source}")
    try:
        payload = read_json(source)
    except (OSError, ValueError) as exc:
        raise UserError(f"无法读取分析文件 {source}：{exc}") from exc
    if not isinstance(payload, dict):
        raise UserError("分析文件必须是 JSON 对象")
    if "analyses" in payload:
        analyses = payload.get("analyses")
        label = str(payload.get("model") or "agent-vision")
    else:
        analyses = payload
        label = "agent-vision"
    if not isinstance(analyses, dict):
        raise UserError("分析文件中的 analyses 必须是“media_key → 分析结果”的对象")
    return {str(key): value for key, value in analyses.items()}, label


def _sheet_cache_path(state_dir: Path, source_path: Path, capacity: int) -> tuple[Path, object]:
    stat = source_path.stat()
    key = sha256_text(f"{source_path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{capacity}|v2")
    return state_dir / "cache" / "sheets" / f"{key}.jpg", stat


def _prefer_seek(media: dict[str, Any]) -> bool:
    pixels = int(media.get("width") or 0) * int(media.get("height") or 0)
    return pixels >= 1920 * 1080 or float(media.get("duration") or 0) >= 30


def analyze_folder(
    root: Path,
    options: dict[str, Any],
    state_dir: Path,
    out_dir: str | None = None,
    analyses: dict[str, dict[str, Any]] | None = None,
    analysis_label: str | None = None,
) -> dict[str, Any]:
    root = root.expanduser().resolve()
    if not root.is_dir():
        raise UserError(f"素材文件夹不存在或不是目录：{root}")
    ffmpeg_path, ffprobe_path, tool_problems = find_media_tools()
    if tool_problems or not ffmpeg_path or not ffprobe_path:
        raise UserError("媒体工具不可用：\n- " + "\n- ".join(tool_problems))

    state_dir.mkdir(parents=True, exist_ok=True)
    sheets_dir = state_dir / "cache" / "sheets"
    cache_dir = state_dir / "cache" / "analysis"
    sheets_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    history = prune_history(load_history(state_dir), root)
    managed_targets = {entry["target"] for entry in history["entries"]}
    reserved_sequences = [int(entry.get("sequence") or 0) for entry in history["entries"]]
    next_sequence = max(reserved_sequences, default=0) + 1

    discovered = _sort_candidates(_iter_video_paths(root, options["recursive"], state_dir), options["sort"])
    discovered_total = len(discovered)
    already_managed: list[dict[str, Any]] = []
    candidates: list[tuple[str, Path]] = []
    for rel, path in discovered:
        if rel in managed_targets:
            already_managed.append(
                {
                    "source": rel,
                    "target": rel,
                    "new_name": Path(rel).name,
                    "status": "already_managed",
                    "reason": "已由本工具命名；跳过以避免重复改名",
                    "warnings": [],
                }
            )
        else:
            candidates.append((rel, path))
    if options.get("limit") is not None:
        candidates = candidates[: options["limit"]]

    run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    plan_dir = Path(out_dir).expanduser().resolve() if out_dir else (state_dir / "plans" / run_id).resolve()
    if (plan_dir / "plan.json").exists() or (plan_dir.is_dir() and any(plan_dir.iterdir())):
        raise UserError(f"输出目录非空，请换一个 --out 目录：{plan_dir}")
    previews_dir = plan_dir / "previews"
    plan_dir.mkdir(parents=True, exist_ok=True)
    previews_dir.mkdir(parents=True, exist_ok=True)

    offline = analyses is not None
    if offline:
        options = dict(options)
        options["model"] = analysis_label or "agent-vision"
        options["base_url"] = "agent-vision (precomputed analyses)"
        options["api_key"] = ""
        client = None
    else:
        client = VisionClient(
            options["base_url"],
            options["model"],
            options["api_key"],
            timeout=options["request_timeout"],
            max_retries=options["max_retries"],
            thinking=options.get("thinking"),
        )
    items: list[dict[str, Any]] = []
    fatal_error = ""
    fatal_seen = False
    capacity = grid_capacity(options["sample_count"])

    for index, (source_rel, source_path) in enumerate(candidates, start=1):
        if fatal_seen:
            items.append(
                {
                    "item_id": f"item-{index:04d}",
                    "source": source_rel,
                    "target": None,
                    "new_name": None,
                    "status": "not_analyzed",
                    "reason": "模型接口出现全局错误，本素材尚未分析",
                    "warnings": [],
                }
            )
            continue
        try:
            media = probe_video(source_path, ffprobe_path)
            sheet_path, stat = _sheet_cache_path(state_dir, source_path, capacity)
            cells = extract_contact_sheet(
                source_path,
                float(media["duration"]),
                sheet_path,
                ffmpeg_path,
                sample_count=capacity,
                timeout=max(120, options["request_timeout"]),
                refresh=options["refresh"],
                prefer_seek=_prefer_seek(media),
            )
            sheet_sha = sha256_file(sheet_path)
            media_key = sha256_text(f"{stat.st_size}|{stat.st_mtime_ns}|{sheet_sha}")
            if offline:
                raw_analysis = analyses.get(media_key)
                if not isinstance(raw_analysis, dict):
                    raise ProviderError(
                        f"分析文件缺少该素材（media_key：{media_key}）；请先对该联系表补写分析结果"
                    )
                analysis = validate_analysis(raw_analysis, options["language"])
                cached = False
            else:
                cache_key = sha256_text(
                    f"{sheet_sha}|{options['model']}|{options['base_url']}|{PROMPT_VERSION}|{options['language']}"
                )
                cache_path = cache_dir / f"{cache_key}.json"
                analysis = None if options["refresh"] else _load_analysis_cache(cache_path, options["language"])
                cached = analysis is not None
                if analysis is None:
                    prompt = build_prompt(
                        options["language"],
                        float(media["duration"]),
                        int(media.get("width") or 0),
                        int(media.get("height") or 0),
                        media.get("fps"),
                        cells,
                    )
                    analysis = client.analyze(sheet_path, prompt, options["language"])
                    write_json(
                        cache_path,
                        {
                            "schema_version": 1,
                            "created_at": now_local_iso(),
                            "model": options["model"],
                            "prompt_version": PROMPT_VERSION,
                            "language": options["language"],
                            "sheet_sha256": sheet_sha,
                            "analysis": analysis,
                        },
                    )

            sequence = next_sequence
            next_sequence += 1
            values, value_warnings = _build_values(options, analysis, media, source_rel, sequence)
            rendered = _render_name(options["template"], values)
            new_name = rendered + source_path.suffix
            target_rel = _target_relative(source_rel, new_name)
            preview_name = f"{media_key[:12]}.jpg"
            shutil.copyfile(sheet_path, previews_dir / preview_name)

            warnings = list(analysis.get("analysis_warnings") or []) + value_warnings
            confidence = float(analysis.get("confidence") or 0.0)
            if analysis.get("multi_shot"):
                warnings.append("识别结果包含多条镜头/场景切换，请确认概括性名称是否合适")
            valid, invalid_reason = validate_new_filename(new_name)
            if len(new_name) > 180 or (os.name == "nt" and len(str(source_path.parent / new_name)) >= 260):
                valid = False
                invalid_reason = "文件名或完整路径过长"
            if not valid:
                status = "conflict"
                reason = invalid_reason
            elif confidence < options["min_confidence"]:
                status = "review"
                reason = f"置信度 {confidence:.2f} 低于阈值 {options['min_confidence']:.2f}"
                warnings.append(reason)
            else:
                status = "ready"
                reason = ""
            items.append(
                {
                    "item_id": f"item-{index:04d}-{media_key[:8]}",
                    "source": source_rel,
                    "target": target_rel,
                    "new_name": new_name,
                    "status": status,
                    "reason": reason,
                    "sequence": sequence,
                    "confidence": confidence,
                    "analysis": analysis,
                    "media": media,
                    "media_key": media_key,
                    "warnings": warnings,
                    "preview": f"previews/{preview_name}",
                    "cached": cached,
                    "model": options["model"],
                }
            )
        except FatalProviderError as exc:
            fatal_seen = True
            fatal_error = str(exc)
            items.append(
                {
                    "item_id": f"item-{index:04d}",
                    "source": source_rel,
                    "target": None,
                    "new_name": None,
                    "status": "error",
                    "reason": str(exc),
                    "warnings": [],
                }
            )
        except ProviderError as exc:
            items.append(
                {
                    "item_id": f"item-{index:04d}",
                    "source": source_rel,
                    "target": None,
                    "new_name": None,
                    "status": "error",
                    "reason": str(exc),
                    "warnings": [],
                }
            )
        except (MediaError, OSError) as exc:
            items.append(
                {
                    "item_id": f"item-{index:04d}",
                    "source": source_rel,
                    "target": None,
                    "new_name": None,
                    "status": "error",
                    "reason": str(exc),
                    "warnings": [],
                }
            )

    # Collision and existing-file checks run after every candidate has been analyzed.
    counts: dict[str, int] = {}
    for item in items:
        if item.get("status") in {"ready", "review"} and item.get("target"):
            collision_key = os.path.normcase(item["target"])
            counts[collision_key] = counts.get(collision_key, 0) + 1
    for item in items:
        if item.get("status") not in {"ready", "review"} or not item.get("target"):
            continue
        target_rel = item["target"]
        target_path = root / target_rel
        if counts.get(os.path.normcase(target_rel), 0) > 1:
            item["status"] = "conflict"
            item["reason"] = "多个素材生成了相同目标名；请调整模板（建议保留 {seq}）"
            item["warnings"].append(item["reason"])
        elif target_path.exists():
            if Path(target_rel) == Path(item["source"]):
                item["status"] = "review"
                item["reason"] = "现有文件名已经等于生成名，无需改名"
                item["warnings"].append(item["reason"])
            else:
                item["status"] = "conflict"
                item["reason"] = "目标文件名已被其他现有文件占用"
                item["warnings"].append(item["reason"])

    all_items = already_managed + items
    summary = {
        "discovered": discovered_total,
        "already_managed": len(already_managed),
        "analyzed": sum(1 for item in items if item.get("analysis")),
        "ready": sum(1 for item in items if item["status"] == "ready"),
        "review": sum(1 for item in items if item["status"] == "review"),
        "conflict": sum(1 for item in items if item["status"] == "conflict"),
        "error": sum(1 for item in items if item["status"] == "error"),
        "not_analyzed": sum(1 for item in items if item["status"] == "not_analyzed"),
        "deferred_by_limit": max(0, discovered_total - len(already_managed) - len(candidates)),
    }
    plan: dict[str, Any] = {
        "schema_version": 1,
        "tool": "cutready",
        "tool_version": __version__,
        "run_id": run_id,
        "created_at": now_local_iso(),
        "root": str(root),
        "state_dir": str(state_dir),
        "options": {
            "project": options["project"],
            "template": options["template"],
            "language": options["language"],
            "min_confidence": options["min_confidence"],
            "date_mode": options["date_mode"],
            "sort": options["sort"],
            "recursive": options["recursive"],
            "sample_count": options["sample_count"],
            "grid_cells": capacity,
            "model": options["model"],
            "base_url": options["base_url"],
            "analysis_mode": "agent" if offline else "api",
            "prompt_version": PROMPT_VERSION,
            "limit": options.get("limit"),
        },
        "summary": summary,
        "fatal_error": fatal_error or None,
        "items": all_items,
    }
    preview_rel_root = os.path.relpath(plan_dir, state_dir).replace("\\", "/")
    plan["plan_dir_relative_to_state"] = preview_rel_root
    write_reports(plan, plan_dir)
    write_json(plan_dir / "plan.json", plan)
    plan["plan_path"] = str(plan_dir / "plan.json")
    plan["review_path"] = str(plan_dir / "review.html")
    plan["csv_path"] = str(plan_dir / "review.csv")
    return plan


def prepare_sheets(
    root: Path,
    state_dir: Path,
    out_dir: str | None = None,
    sample_count: int = 9,
    recursive: bool = True,
    sort_mode: str = "name",
    limit: int | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    """Generate contact sheets and a manifest for agent-led visual analysis.

    This path never contacts a model provider. An agent can inspect each sheet with
    its image-reading tool, write analyses keyed by media_key, and feed that file
    to analyze_folder(..., analyses=...).
    """
    root = root.expanduser().resolve()
    if not root.is_dir():
        raise UserError(f"素材文件夹不存在或不是目录：{root}")
    if not 4 <= int(sample_count) <= 12:
        raise UserError("sample_count 需在 4–12 之间（默认 9）")
    if limit is not None and int(limit) < 1:
        raise UserError("limit 必须大于 0")
    ffmpeg_path, ffprobe_path, tool_problems = find_media_tools()
    if tool_problems or not ffmpeg_path or not ffprobe_path:
        raise UserError("媒体工具不可用：\n- " + "\n- ".join(tool_problems))

    state_dir.mkdir(parents=True, exist_ok=True)
    sheets_cache = state_dir / "cache" / "sheets"
    sheets_cache.mkdir(parents=True, exist_ok=True)
    history = prune_history(load_history(state_dir), root)
    managed_targets = {entry["target"] for entry in history["entries"]}
    discovered = _sort_candidates(_iter_video_paths(root, recursive, state_dir), sort_mode)
    candidates = [(rel, path) for rel, path in discovered if rel not in managed_targets]
    total_candidates = len(candidates)
    if limit is not None:
        candidates = candidates[: int(limit)]

    run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    output = Path(out_dir).expanduser().resolve() if out_dir else (state_dir / "analysis" / run_id).resolve()
    if output.exists() and any(output.iterdir()):
        raise UserError(f"输出目录非空，请换一个 --out 目录：{output}")
    sheet_out = output / "sheets"
    sheet_out.mkdir(parents=True, exist_ok=True)

    capacity = grid_capacity(sample_count)
    items: list[dict[str, Any]] = []
    for index, (source_rel, source_path) in enumerate(candidates, start=1):
        try:
            media = probe_video(source_path, ffprobe_path)
            cache_path, stat = _sheet_cache_path(state_dir, source_path, capacity)
            cells = extract_contact_sheet(
                source_path,
                float(media["duration"]),
                cache_path,
                ffmpeg_path,
                sample_count=capacity,
                timeout=120,
                refresh=refresh,
                prefer_seek=_prefer_seek(media),
            )
            sheet_sha = sha256_file(cache_path)
            media_key = sha256_text(f"{stat.st_size}|{stat.st_mtime_ns}|{sheet_sha}")
            stem = clean_optional_field(Path(source_rel).stem, limit=40) or "clip"
            sheet_name = f"{index:04d}_{stem}.jpg"
            shutil.copyfile(cache_path, sheet_out / sheet_name)
            items.append(
                {
                    "index": index,
                    "source": source_rel,
                    "status": "sheet_ready",
                    "media_key": media_key,
                    "sheet": f"sheets/{sheet_name}",
                    "media": media,
                    "grid_cells": cells,
                }
            )
        except (MediaError, OSError) as exc:
            items.append(
                {
                    "index": index,
                    "source": source_rel,
                    "status": "error",
                    "reason": str(exc),
                }
            )

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "kind": "agent-vision-sheets",
        "created_at": now_local_iso(),
        "root": str(root),
        "state_dir": str(state_dir),
        "sample_count": sample_count,
        "grid_cells": capacity,
        "summary": {
            "discovered": len(discovered),
            "already_managed": len(discovered) - total_candidates,
            "selected": len(candidates),
            "sheet_ready": sum(1 for item in items if item["status"] == "sheet_ready"),
            "error": sum(1 for item in items if item["status"] == "error"),
            "deferred_by_limit": max(0, total_candidates - len(candidates)),
        },
        "items": items,
    }
    manifest_path = output / "manifest.json"
    write_json(manifest_path, manifest)
    manifest["manifest_path"] = str(manifest_path)
    return manifest
