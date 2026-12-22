from __future__ import annotations

import argparse
import json
import platform
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .config import DEFAULT_TEMPLATE, load_config, resolve_plan_options, resolve_provider
from .materials_report import write_materials_report
from .media import ffmpeg_version, find_media_tools
from .operations import apply_plan, undo
from .planner import analyze_folder, load_analyses_file, prepare_sheets, resolve_state_dir
from .report import STATUS_LABELS
from .util import UserError, configure_stdout, read_json


def _add_model_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--base-url", help="OpenAI 兼容接口地址，例如 https://host/v1；也可用 CUTREADY_AI_BASE_URL")
    parser.add_argument("--model", help="支持图像输入的模型名；也可用 CUTREADY_AI_MODEL")
    parser.add_argument("--api-key-env", help="保存 API Key 的环境变量名（默认 CUTREADY_AI_API_KEY）")
    parser.add_argument("--request-timeout", type=int, help="单次模型请求超时秒数（默认 180）")
    parser.add_argument("--config", help="config.json 路径")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cutready",
        description="按电影后期素材管理逻辑，用视觉模型识别视频内容并安全重命名（先预演，后执行，可撤销）。",
    )
    parser.add_argument("--version", action="version", version=f"CutReady 剪前 {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="检查 FFmpeg、Python、模型配置是否可用")
    doctor.add_argument("--root", default=".", help="要处理的素材文件夹，默认当前目录")
    doctor.add_argument("--config", help="config.json 路径")
    doctor.add_argument("--json", action="store_true", help="输出 JSON")

    plan = sub.add_parser("plan", help="抽帧、识别内容、生成改名预演（不修改视频文件）")
    plan.add_argument("folder", help="视频素材文件夹；递归扫描子目录")
    plan.add_argument("--project", help="项目前缀；默认取素材文件夹名")
    plan.add_argument("--template", help=f"命名模板；默认 {DEFAULT_TEMPLATE}")
    plan.add_argument("--language", choices=["zh", "en"], help="AI 标签语言：zh 简体中文 / en 英文（默认 zh）")
    plan.add_argument("--min-confidence", type=float, help="低于该置信度的素材只进入待确认，不改名（默认 0.6）")
    plan.add_argument("--date-mode", choices=["auto", "created", "modified", "none"], help="日期字段来源（默认 auto：嵌入拍摄时间）")
    plan.add_argument("--sort", choices=["name", "created", "modified"], help="顺序号分配顺序（默认 name 自然排序）")
    plan.add_argument("--recursive", action=argparse.BooleanOptionalAction, help="是否递归子目录（默认递归）")
    plan.add_argument("--sample-count", type=int, help="每个视频抽帧数量 4–12（默认 9，自动补齐到 3 的倍数）")
    plan.add_argument("--limit", type=int, help="本次最多分析多少个新素材（用于先试跑一小批）")
    plan.add_argument("--out", help="预演报告输出目录；默认写入状态目录的 plans/<run_id>")
    plan.add_argument("--state-dir", help="状态/缓存/日志目录；默认 <素材文件夹>/.cutready")
    plan.add_argument("--refresh", action="store_true", help="忽略分析缓存并重新抽取联系表（会再次调用模型）")
    plan.add_argument(
        "--analysis-file",
        help="读图代理模式：使用预先写好的分析 JSON（按 manifest 的 media_key 对应），不调用模型接口",
    )
    _add_model_options(plan)

    sheets = sub.add_parser("sheets", help="只生成联系表和 manifest，供能读图的 Agent 离线分析（不调用模型）")
    sheets.add_argument("folder", help="视频素材文件夹")
    sheets.add_argument("--out", help="联系表与 manifest.json 的输出目录；默认写入状态目录的 analysis/<run_id>")
    sheets.add_argument("--state-dir", help="状态/缓存目录；默认 <素材文件夹>/.cutready")
    sheets.add_argument("--sample-count", type=int, default=9, help="每个视频抽帧数量 4–12（默认 9）")
    sheets.add_argument("--sort", choices=["name", "created", "modified"], default="name", help="处理顺序（默认 name）")
    sheets.add_argument("--limit", type=int, help="本次最多生成多少个新素材的联系表")
    sheets.add_argument("--recursive", action=argparse.BooleanOptionalAction, default=True, help="是否递归子目录（默认递归）")
    sheets.add_argument("--refresh", action="store_true", help="忽略联系表缓存并重新抽帧")

    apply_cmd = sub.add_parser("apply", help="执行预演中状态为 ready 的改名，并写入可撤销日志")
    apply_cmd.add_argument("plan_file", help="plan 命令生成的 plan.json")

    undo_cmd = sub.add_parser("undo", help="按最近一次（或指定）日志撤销改名")
    undo_cmd.add_argument("target", nargs="?", default=".", help="素材文件夹、.cutready 状态目录或 journal JSON 路径")

    materials_cmd = sub.add_parser("materials", help="生成或更新完成后的素材表 UI（materials.html + materials.csv）")
    materials_cmd.add_argument("plan_file", help="plan 命令生成的 plan.json（执行后会按当前文件名生成）")
    materials_cmd.add_argument("--analysis-file", help="可选：用新的分析 JSON 覆盖表格中的景别、影调等字段")
    return parser


def _doctor(args: argparse.Namespace) -> int:
    config, config_path = load_config(args.config)
    provider, provider_problems = resolve_provider(args, config)
    ffmpeg_path, ffprobe_path, media_problems = find_media_tools()
    root = Path(args.root).expanduser().resolve()
    problems = list(provider_problems) + list(media_problems)
    root_problem = ""
    if not root.is_dir():
        root_problem = f"素材目录不存在：{root}"
        problems.append(root_problem)
    version = ""
    if ffmpeg_path and not media_problems:
        try:
            version = ffmpeg_version(ffmpeg_path)
        except UserError as exc:
            problems.append(str(exc))
    report = {
        "ready": not problems,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "ffmpeg": ffmpeg_path,
        "ffprobe": ffprobe_path,
        "ffmpeg_version": version,
        "root": str(root),
        "config_path": str(config_path),
        "config_exists": config_path.exists(),
        "base_url": provider["base_url"],
        "model": provider["model"],
        "api_key_env": provider["api_key_env"],
        "api_key_present": bool(provider["api_key"]),
        "problems": problems,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"CutReady 剪前 {__version__} · 环境检查")
        print(f"  Python        {report['python']} ({report['platform']})")
        print(f"  FFmpeg        {ffmpeg_path or '未找到'}")
        print(f"  FFprobe       {ffprobe_path or '未找到'}")
        if version:
            print(f"  版本          {version}")
        print(f"  素材目录      {root}")
        print(f"  配置文件      {config_path}{'' if report['config_exists'] else '（不存在，可使用环境变量）'}")
        print(f"  模型接口      {provider['base_url'] or '未配置'}")
        print(f"  视觉模型      {provider['model'] or '未配置'}")
        print(f"  API Key       {'已设置：' + provider['api_key_env'] if report['api_key_present'] else '未设置'}")
        if problems:
            print("\n尚未就绪：")
            for problem in problems:
                print(f"  - {problem}")
            if provider_problems and not media_problems and not root_problem:
                print("\n媒体工具和目录已就绪；如果没有 API 配置，且调用你的 Agent 能读图，可使用代理模式：")
                print("  cutready sheets \"<素材文件夹>\" → Agent 逐张读图 → plan --analysis-file <analyses.json>")
        else:
            print("\n环境就绪。下一步：cutready plan \"<素材文件夹地址>\"")
    return 0 if not problems else 1


def _print_plan(plan: dict[str, Any]) -> None:
    summary = plan["summary"]
    print("命名预演完成（未修改任何视频文件）")
    print(f"  素材目录：{plan['root']}")
    print(
        "  扫描 {discovered} 个视频 · 可改名 {ready} · 待确认 {review} · 冲突/超限 {conflict} · 失败 {error} · 已处理跳过 {already_managed}".format(
            **summary
        )
    )
    if summary.get("not_analyzed") or summary.get("deferred_by_limit"):
        print(f"  未分析 {summary.get('not_analyzed', 0)} · 受 --limit 延后 {summary.get('deferred_by_limit', 0)}")
    active = [item for item in plan["items"] if item.get("status") != "already_managed"]
    display = [item for item in active if item.get("status") in {"ready", "review", "conflict", "error"}]
    if display:
        print("\n命名预览：")
        limit = 35
        for item in display[:limit]:
            status = STATUS_LABELS.get(item.get("status"), item.get("status", ""))
            if item.get("new_name"):
                print(f"  [{status}] {item['source']}  →  {item['new_name']}")
            else:
                print(f"  [{status}] {item['source']}  （{item.get('reason', '')}）")
        if len(display) > limit:
            print(f"  ……另有 {len(display) - limit} 项，请查看完整报告。")
    print(f"\n可读报告：{plan['review_path']}")
    print(f"  表格版：{plan['csv_path']}")
    print(f"  计划：  {plan['plan_path']}")
    if plan.get("fatal_error"):
        print(f"\n模型接口发生全局错误，已停止后续分析：{plan['fatal_error']}")
    print("\n确认无误后执行：")
    print(f'  cutready apply "{plan["plan_path"]}"')
    print("执行后可按输出提示一键撤销。")


def _plan(args: argparse.Namespace) -> int:
    config, _ = load_config(args.config)
    root = Path(args.folder).expanduser().resolve()
    state_dir = resolve_state_dir(root, args.state_dir)
    if args.analysis_file:
        analyses, label = load_analyses_file(args.analysis_file)
        options = resolve_plan_options(args, config, root, require_provider=False)
        plan = analyze_folder(root, options, state_dir, out_dir=args.out, analyses=analyses, analysis_label=label)
    else:
        options = resolve_plan_options(args, config, root)
        plan = analyze_folder(root, options, state_dir, out_dir=args.out)
    _print_plan(plan)
    summary = plan["summary"]
    return 1 if summary.get("error", 0) or summary.get("not_analyzed", 0) or plan.get("fatal_error") else 0


def _sheets(args: argparse.Namespace) -> int:
    root = Path(args.folder).expanduser().resolve()
    state_dir = resolve_state_dir(root, args.state_dir)
    manifest = prepare_sheets(
        root,
        state_dir,
        out_dir=args.out,
        sample_count=args.sample_count,
        recursive=args.recursive,
        sort_mode=args.sort,
        limit=args.limit,
        refresh=args.refresh,
    )
    summary = manifest["summary"]
    print("联系表已生成（未调用模型，未修改视频文件名）")
    print(
        f"  目录：{manifest['root']} · 发现 {summary['discovered']} 个视频"
        f" · 本次 {summary['selected']} 个 · 成功 {summary['sheet_ready']} · 失败 {summary['error']}"
    )
    if summary.get("already_managed"):
        print(f"  已由本工具命名并跳过：{summary['already_managed']}")
    if summary.get("deferred_by_limit"):
        print(f"  受 --limit 延后：{summary['deferred_by_limit']}")
    print(f"  Manifest：{manifest['manifest_path']}")
    print("\nAgent 读图后，把分析写到 JSON：")
    print('  {"schema_version":1,"model":"agent-vision","analyses":{"<media_key>":{...}}}')
    print("然后运行：")
    print(f'  cutready plan "{manifest["root"]}" --analysis-file "<analyses.json>"')
    return 1 if summary.get("error") else 0


def _apply(args: argparse.Namespace) -> int:
    result = apply_plan(args.plan_file)
    print(f"已改名 {len(result['applied'])} 个文件：")
    for entry in result["applied"]:
        print(f"  {entry['source']}  →  {entry['target']}")
    print(f"\n执行日志：{result['journal_path']}")
    materials = result.get("materials") or {}
    if materials.get("html_path"):
        print(f"素材表：{materials['html_path']}")
        print(f"  素材表 CSV（原有 review.csv / 文件名对照 CSV 继续保留）：{materials['csv_path']}")
    elif materials.get("error"):
        print(f"提示：改名已完成，但素材表生成失败：{materials['error']}")
        print("排查后可运行 cutready materials 重新生成。")
    print("如需撤销，运行：")
    print(f'  cutready undo "{result["state_dir"]}"')
    return 0


def _materials(args: argparse.Namespace) -> int:
    path = Path(args.plan_file).expanduser().resolve()
    if not path.is_file():
        raise UserError(f"找不到计划文件：{path}")
    try:
        plan = read_json(path)
    except (OSError, ValueError) as exc:
        raise UserError(f"无法读取计划文件：{exc}") from exc
    if not isinstance(plan, dict) or not isinstance(plan.get("items"), list):
        raise UserError("计划文件格式不受支持")
    overrides = None
    if args.analysis_file:
        overrides, _ = load_analyses_file(args.analysis_file)
    result = write_materials_report(plan, path.parent, analyses=overrides)
    counts = result["counts"]
    print(f"素材表已生成：{result['html_path']}")
    print(f"  CSV：{result['csv_path']}")
    print(
        f"  素材 {counts['total']} · 已改名 {counts['renamed']} · 待确认 {counts['pending']} · 代表帧 {result['thumbs']}"
    )
    if not result["applied"]:
        print("  提示：该计划尚未执行，当前表中的‘现文件名’仍是源文件名。")
    return 0


def _undo(args: argparse.Namespace) -> int:
    result = undo(args.target)
    print(f"已恢复 {len(result['restored'])} 个文件名。")
    for entry in result["restored"]:
        print(f"  {entry['from']}  →  {entry['to']}")
    print(f"撤销日志：{result['journal_path']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    configure_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            return _doctor(args)
        if args.command == "plan":
            return _plan(args)
        if args.command == "sheets":
            return _sheets(args)
        if args.command == "apply":
            return _apply(args)
        if args.command == "undo":
            return _undo(args)
        if args.command == "materials":
            return _materials(args)
    except UserError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        return 130
    parser.error("未知命令")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
