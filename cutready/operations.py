from __future__ import annotations

import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .materials_report import write_materials_report
from .planner import load_history, now_local_iso, save_history
from .util import UserError, read_json, safe_relative_path, validate_new_filename, write_json


def _as_relative(value: Any, label: str) -> Path:
    try:
        return safe_relative_path(value)
    except UserError as exc:
        raise UserError(f"{label} 路径不合法：{value!r}") from exc


def _relative_to_root(root: Path, rel: Path) -> Path:
    candidate = root / rel
    if not candidate.resolve(strict=False).is_relative_to(root.resolve()):
        raise UserError(f"路径解析后超出素材根目录：{rel.as_posix()}")
    return candidate


def _journal_file(state_dir: Path, run_id: str) -> Path:
    return state_dir / "journals" / f"apply-{run_id}.json"


def _return_result(applied: list[dict[str, Any]], journal: dict[str, Any], journal_path: Path) -> dict[str, Any]:
    return {
        "applied": applied,
        "journal_path": str(journal_path),
        "journal": journal,
        "state_dir": journal.get("state_dir"),
    }


def _preflight_apply(root: Path, items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    problems: list[str] = []
    checked: list[dict[str, Any]] = []
    seen_sources: set[str] = set()
    seen_targets: set[str] = set()
    for item in items:
        item_id = item.get("item_id", "?")
        try:
            source_rel = _as_relative(item.get("source"), "source")
            target_rel = _as_relative(item.get("target"), "target")
        except UserError as exc:
            problems.append(f"{item_id}: {exc}")
            continue
        new_name = item.get("new_name")
        if not isinstance(new_name, str):
            problems.append(f"{item_id}: 缺少 new_name")
            continue
        valid, invalid_reason = validate_new_filename(new_name)
        if not valid:
            problems.append(f"{item_id}: {invalid_reason}")
            continue
        if target_rel.parent != source_rel.parent or target_rel.name != new_name:
            problems.append(f"{item_id}: 计划试图移动目录或改写非文件名部分，已拒绝")
            continue
        try:
            source_abs = _relative_to_root(root, source_rel)
            target_abs = _relative_to_root(root, target_rel)
        except UserError as exc:
            problems.append(f"{item_id}: {exc}")
            continue

        source_key = source_rel.as_posix()
        target_key = target_rel.as_posix()
        if source_key in seen_sources:
            problems.append(f"{item_id}: 同一源文件在计划中出现多次")
            continue
        target_collision_key = os.path.normcase(target_key)
        if target_collision_key in seen_targets:
            problems.append(f"{item_id}: 多个条目使用同一目标路径")
            continue
        seen_sources.add(source_key)
        seen_targets.add(target_collision_key)

        if source_rel == target_rel:
            problems.append(f"{item_id}: 源文件和目标文件相同")
            continue
        if source_abs.is_symlink():
            problems.append(f"{item_id}: 源文件是符号链接，已拒绝")
            continue
        if not source_abs.is_file():
            problems.append(f"{item_id}: 源文件已不存在（是否已被其他程序改名？）")
            continue
        if target_abs.exists() or target_abs.is_symlink():
            problems.append(f"{item_id}: 目标文件已存在：{target_key}")
            continue
        if os.name == "nt" and len(str(target_abs)) >= 260:
            problems.append(f"{item_id}: 完整目标路径达到 Windows 旧版 260 字符上限")
            continue
        expected_media = item.get("media") or {}
        try:
            stat = source_abs.stat()
            if stat.st_size != expected_media.get("size") or stat.st_mtime_ns != expected_media.get("mtime_ns"):
                problems.append(f"{item_id}: 源素材在预演后已发生变化，请重新 plan")
                continue
        except OSError as exc:
            problems.append(f"{item_id}: 无法读取源素材状态：{exc}")
            continue
        checked.append(item)
    return checked, problems


def apply_plan(plan_path: str) -> dict[str, Any]:
    path = Path(plan_path).expanduser().resolve()
    if not path.is_file():
        raise UserError(f"找不到计划文件：{path}")
    try:
        plan = read_json(path)
    except (OSError, ValueError) as exc:
        raise UserError(f"无法读取计划文件：{exc}") from exc
    if not isinstance(plan, dict) or plan.get("schema_version") != 1 or not isinstance(plan.get("items"), list):
        raise UserError("计划文件格式不受支持")
    root = Path(str(plan.get("root") or "")).expanduser().resolve()
    if not root.is_dir():
        raise UserError(f"计划中的素材根目录不存在：{root}")
    ready = [item for item in plan["items"] if isinstance(item, dict) and item.get("status") == "ready"]
    if not ready:
        raise UserError("计划中没有状态为 ready 的可改名条目；请先处理“待确认”或“冲突”项")

    checked, problems = _preflight_apply(root, ready)
    if problems:
        shown = problems[:12]
        more = f"\n- ……另有 {len(problems) - len(shown)} 项" if len(problems) > len(shown) else ""
        raise UserError("预检未通过，未修改任何文件：\n- " + "\n- ".join(shown) + more)

    state_value = plan.get("state_dir")
    state_dir = Path(str(state_value)).expanduser().resolve() if state_value else (root / ".cutready").resolve()
    journal_dir = state_dir / "journals"
    journal_dir.mkdir(parents=True, exist_ok=True)
    run_id = str(plan.get("run_id") or uuid.uuid4().hex[:12])
    journal_path = _journal_file(state_dir, run_id)
    if journal_path.exists():
        try:
            previous = read_json(journal_path)
        except (OSError, ValueError):
            previous = {}
        if previous.get("status") != "rolled_back":
            raise UserError(
                f"该计划已有执行日志（状态：{previous.get('status', '未知')}）：{journal_path}\n"
                "如上次执行未完成，请先对该目录运行 undo 恢复，再重新 plan。"
            )

    short_id = uuid.uuid4().hex[:6]
    operations: list[dict[str, Any]] = []
    for index, item in enumerate(checked, start=1):
        source_rel = _as_relative(item["source"], "source")
        target_rel = _as_relative(item["target"], "target")
        temp_rel = source_rel.parent / f".fr-{short_id}-{index:04d}.tmp"
        temp_abs = _relative_to_root(root, temp_rel)
        if temp_abs.exists():
            raise UserError(f"临时文件名已存在，无法安全执行：{temp_rel.as_posix()}")
        operations.append(
            {
                "source": source_rel.as_posix(),
                "target": target_rel.as_posix(),
                "temp": temp_rel.as_posix(),
                "state": "pending",
                "media_key": item.get("media_key"),
                "sequence": item.get("sequence"),
            }
        )

    journal: dict[str, Any] = {
        "schema_version": 1,
        "id": run_id,
        "plan_path": str(path),
        "root": str(root),
        "state_dir": str(state_dir),
        "status": "preparing",
        "created_at": now_local_iso(),
        "completed_at": None,
        "operations": operations,
    }
    write_json(journal_path, journal)
    journal["status"] = "applying"
    write_json(journal_path, journal)

    try:
        for operation in operations:
            source_abs = _relative_to_root(root, Path(operation["source"]))
            temp_abs = _relative_to_root(root, Path(operation["temp"]))
            if source_abs.is_symlink() or not source_abs.is_file() or temp_abs.exists():
                raise OSError(f"暂存前状态异常：{operation['source']}")
            os.rename(source_abs, temp_abs)
            operation["state"] = "staged"
            write_json(journal_path, journal)
        for operation in operations:
            temp_abs = _relative_to_root(root, Path(operation["temp"]))
            target_abs = _relative_to_root(root, Path(operation["target"]))
            if not temp_abs.is_file() or target_abs.exists() or target_abs.is_symlink():
                raise OSError(f"落盘前状态异常：{operation['target']}")
            os.rename(temp_abs, target_abs)
            operation["state"] = "moved"
            write_json(journal_path, journal)
    except Exception as exc:
        rollback_error = ""
        try:
            _restore_operations(root, operations)
        except Exception as rollback_exc:  # pragma: no cover - last-resort reporting path
            rollback_error = str(rollback_exc)
        journal["status"] = "rolled_back" if not rollback_error else "rollback_incomplete"
        journal["error"] = f"{type(exc).__name__}: {exc}"
        journal["rollback_error"] = rollback_error or None
        journal["rolled_back_at"] = now_local_iso()
        write_json(journal_path, journal)
        if rollback_error:
            raise UserError(
                f"改名过程中出错，且自动回滚未完全成功：{exc}\n回滚问题：{rollback_error}\n"
                f"日志：{journal_path}\n修复占用/权限问题后，对该目录运行 undo。"
            ) from exc
        raise UserError(
            f"改名过程中出错，已回滚到原文件名：{exc}\n日志：{journal_path}"
        ) from exc

    journal["status"] = "completed"
    journal["completed_at"] = now_local_iso()
    write_json(journal_path, journal)

    _update_history_after_apply(state_dir, plan, operations)
    try:
        materials = write_materials_report(plan, Path(path).parent, applied=True)
    except Exception as exc:  # a report failure must never turn a completed rename into a rollback
        materials = {"error": f"{type(exc).__name__}: {exc}"}
    applied = [
        {"source": operation["source"], "target": operation["target"]}
        for operation in operations
        if operation["state"] == "moved"
    ]
    result = _return_result(applied, journal, journal_path)
    result["materials"] = materials
    return result


def _update_history_after_apply(state_dir: Path, plan: dict[str, Any], operations: list[dict[str, Any]]) -> None:
    history = load_history(state_dir)
    run_id = str(plan.get("run_id"))
    entries = [entry for entry in history["entries"] if entry.get("plan_id") != run_id]
    project = str((plan.get("options") or {}).get("project") or "")
    for operation in operations:
        entries.append(
            {
                "plan_id": run_id,
                "media_key": operation.get("media_key"),
                "source": operation["source"],
                "target": operation["target"],
                "sequence": operation.get("sequence"),
                "project": project,
                "applied_at": now_local_iso(),
            }
        )
    save_history(state_dir, {"schema_version": 1, "entries": entries})


def _operation_state(root: Path, operation: dict[str, Any]) -> tuple[Path, Path, Path]:
    source_rel = _as_relative(operation.get("source"), "source")
    target_rel = _as_relative(operation.get("target"), "target")
    temp_rel = _as_relative(operation.get("temp"), "temp")
    if target_rel.parent != source_rel.parent or temp_rel.parent != source_rel.parent:
        raise UserError("撤销日志试图跨目录移动文件，已拒绝")
    return (
        _relative_to_root(root, source_rel),
        _relative_to_root(root, target_rel),
        _relative_to_root(root, temp_rel),
    )


def _inspect_recovery(root: Path, operations: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    actions: list[str] = []
    problems: list[str] = []
    for operation in operations:
        try:
            source_abs, target_abs, temp_abs = _operation_state(root, operation)
        except UserError as exc:
            problems.append(str(exc))
            actions.append("invalid")
            continue
        exists = [source_abs.is_file(), temp_abs.is_file(), target_abs.is_file()]
        symlinks = [source_abs.is_symlink(), temp_abs.is_symlink(), target_abs.is_symlink()]
        if any(symlinks):
            problems.append(f"发现符号链接，已停止：{operation.get('target')}")
            actions.append("conflict")
        elif sum(exists) == 0:
            problems.append(f"源文件、临时文件、目标文件都不存在：{operation.get('source')}")
            actions.append("missing")
        elif sum(exists) > 1:
            problems.append(f"源文件/临时文件/目标文件有多个同时存在，无法安全判断：{operation.get('source')}")
            actions.append("conflict")
        elif exists[0]:
            actions.append("keep_source")
        elif exists[1]:
            actions.append("restore_temp")
        else:
            actions.append("restore_target")
    return actions, problems


def _restore_operations(root: Path, operations: list[dict[str, Any]]) -> None:
    actions, problems = _inspect_recovery(root, operations)
    if problems:
        raise UserError("；".join(problems))
    for operation, action in zip(reversed(operations), reversed(actions)):
        source_abs, target_abs, temp_abs = _operation_state(root, operation)
        if action == "keep_source":
            operation["state"] = "restored"
            continue
        if action == "restore_temp":
            os.rename(temp_abs, source_abs)
        elif action == "restore_target":
            os.rename(target_abs, source_abs)
        else:  # pragma: no cover - guarded by _inspect_recovery
            raise UserError(f"未知的恢复动作：{action}")
        operation["state"] = "restored"


def _find_latest_journal(state_dir: Path) -> Path | None:
    journals_dir = state_dir / "journals"
    if not journals_dir.is_dir():
        return None
    candidates: list[Path] = []
    for path in journals_dir.glob("*.json"):
        try:
            payload = read_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict) and payload.get("status") in {
            "completed",
            "applying",
            "rolling_back",
            "rollback_incomplete",
        }:
            candidates.append(path)
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime_ns)


def undo(target: str | Path) -> dict[str, Any]:
    target_path = Path(target).expanduser().resolve()
    if target_path.is_file():
        journal_path = target_path
        state_dir = None
    else:
        if (target_path / ".cutready").is_dir():
            state_dir = target_path / ".cutready"
        elif target_path.name == ".cutready":
            state_dir = target_path
        else:
            state_dir = target_path / ".cutready"
        if not state_dir.is_dir():
            raise UserError(f"找不到本工具的日志目录：{state_dir}")
        latest = _find_latest_journal(state_dir)
        if latest is None:
            raise UserError(f"没有找到可撤销的改名日志：{state_dir / 'journals'}")
        journal_path = latest
    if not journal_path.is_file():
        raise UserError(f"找不到撤销日志：{journal_path}")
    try:
        journal = read_json(journal_path)
    except (OSError, ValueError) as exc:
        raise UserError(f"无法读取撤销日志：{exc}") from exc
    if not isinstance(journal, dict) or not isinstance(journal.get("operations"), list):
        raise UserError("撤销日志格式不受支持")
    status = journal.get("status")
    if status == "rolled_back":
        raise UserError(f"这份日志已经完成撤销：{journal_path}")
    if status == "preparing":
        raise UserError("这份日志显示改名尚未开始，无需撤销")
    root = Path(str(journal.get("root") or "")).expanduser().resolve()
    if not root.is_dir():
        raise UserError(f"日志中的素材根目录不存在：{root}")
    operations = journal["operations"]
    actions, problems = _inspect_recovery(root, operations)
    if problems:
        shown = problems[:10]
        raise UserError("无法安全撤销，未修改任何文件：\n- " + "\n- ".join(shown))
    if all(action == "keep_source" for action in actions):
        journal["status"] = "rolled_back"
        journal["rolled_back_at"] = now_local_iso()
        write_json(journal_path, journal)
        _remove_history_for_run(journal, state_dir)
        return {
            "restored": [],
            "already_restored": len(operations),
            "journal_path": str(journal_path),
            "journal": journal,
        }

    journal["status"] = "rolling_back"
    write_json(journal_path, journal)
    restored: list[dict[str, str]] = []
    try:
        for operation, action in zip(reversed(operations), reversed(actions)):
            source_abs, target_abs, temp_abs = _operation_state(root, operation)
            if action == "keep_source":
                operation["state"] = "restored"
                continue
            if action == "restore_temp":
                if source_abs.exists() or source_abs.is_symlink():
                    raise OSError(f"原文件名已被占用：{operation['source']}")
                os.rename(temp_abs, source_abs)
            elif action == "restore_target":
                if source_abs.exists() or source_abs.is_symlink():
                    raise OSError(f"原文件名已被占用：{operation['source']}")
                os.rename(target_abs, source_abs)
            else:  # pragma: no cover - guarded above
                raise OSError(f"未知的恢复动作：{action}")
            operation["state"] = "restored"
            restored.append({"from": operation["target"], "to": operation["source"]})
            write_json(journal_path, journal)
    except Exception as exc:
        journal["error"] = f"{type(exc).__name__}: {exc}"
        write_json(journal_path, journal)
        raise UserError(
            f"撤销过程中出错，已停止：{exc}\n日志：{journal_path}\n"
            "请排除文件占用/权限问题后，再次对同一目录运行 undo；工具会按日志续做。"
        ) from exc
    journal["status"] = "rolled_back"
    journal["rolled_back_at"] = now_local_iso()
    write_json(journal_path, journal)
    _remove_history_for_run(journal, state_dir)
    return {
        "restored": restored,
        "already_restored": len(operations) - len(restored),
        "journal_path": str(journal_path),
        "journal": journal,
    }


def _remove_history_for_run(journal: dict[str, Any], state_dir: Path | None) -> None:
    candidate = state_dir
    if candidate is None:
        raw = journal.get("state_dir")
        candidate = Path(str(raw)).expanduser().resolve() if raw else None
    if candidate is None or not (candidate / "history.json").exists():
        return
    history = load_history(candidate)
    run_id = journal.get("id")
    history["entries"] = [entry for entry in history["entries"] if entry.get("plan_id") != run_id]
    save_history(candidate, history)
