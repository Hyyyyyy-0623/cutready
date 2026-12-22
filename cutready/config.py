from __future__ import annotations

import json
import os
import string
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .util import UserError, clean_optional_field, normalize_text, read_json


DEFAULT_TEMPLATE = "{project}_{date}_{scene}-{subject}-{action}_{shot}-{angle}-{movement}_{seq}"
LANGUAGES = ("zh", "en")
DATE_MODES = ("auto", "created", "modified", "none")
SORTS = ("name", "created", "modified")
TEMPLATE_FIELDS = {
    "project",
    "date",
    "scene",
    "subject",
    "action",
    "tone",
    "shot",
    "angle",
    "movement",
    "seq",
    "original_stem",
    "camera",
    "width",
    "height",
    "fps",
    "duration",
}


def default_config_path() -> Path:
    override = _read_env("CUTREADY_CONFIG") or _read_env("CUTREADY_RENAMER_CONFIG")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".cutready" / "config.json"


def _windows_user_env(name: str) -> str:
    """Read a persisted Windows user environment variable without needing a new shell."""
    if os.name != "nt":
        return ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, name)
    except (OSError, ImportError):
        return ""
    return value.strip() if isinstance(value, str) else ""


def _read_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if value:
        return value
    if os.environ.get("CUTREADY_DISABLE_USER_ENV") == "1":
        return ""
    return _windows_user_env(name)


def load_config(explicit: str | None = None) -> tuple[dict[str, Any], Path]:
    path = Path(explicit).expanduser() if explicit else default_config_path()
    if not path.exists():
        if explicit:
            raise UserError(f"找不到配置文件：{path}")
        return {}, path
    try:
        data = read_json(path)
    except (OSError, ValueError) as exc:
        raise UserError(f"无法读取配置文件 {path}：{exc}") from exc
    if not isinstance(data, dict):
        raise UserError(f"配置文件必须是 JSON 对象：{path}")
    return data, path


def _setting(args: Any, config: dict[str, Any], attr: str, env_name: str | None, key: str | None, default: Any) -> Any:
    value = getattr(args, attr, None)
    if value is not None:
        return value
    if env_name:
        env_value = _read_env(env_name)
        if env_value:
            return env_value
    if key and config.get(key) is not None:
        return config[key]
    return default


def _looks_local(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".localhost")


def resolve_provider(args: Any, config: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    base_url = normalize_text(str(_setting(args, config, "base_url", "CUTREADY_AI_BASE_URL", "base_url", "")))
    model = normalize_text(str(_setting(args, config, "model", "CUTREADY_AI_MODEL", "model", "")))
    api_key_env = normalize_text(
        str(_setting(args, config, "api_key_env", "CUTREADY_AI_API_KEY_ENV", "api_key_env", "CUTREADY_AI_API_KEY"))
    ) or "CUTREADY_AI_API_KEY"
    timeout = _setting(args, config, "request_timeout", None, "request_timeout", 180)
    max_retries = int(config.get("max_retries", 3))
    thinking_raw = str(config.get("thinking") or "auto").strip().lower()

    problems: list[str] = []
    if not base_url:
        problems.append("未配置 OpenAI 兼容接口地址（--base-url、CUTREADY_AI_BASE_URL 或 config.json 的 base_url）")
    else:
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            problems.append("base_url 必须是完整的 http(s) 地址，例如 https://example.com/v1")
        elif parsed.username or parsed.password or parsed.query or parsed.fragment:
            problems.append("base_url 不应包含用户名、密码、查询参数或片段；密钥请只通过环境变量提供")
    if not model:
        problems.append("未配置视觉模型名称（--model、CUTREADY_AI_MODEL 或 config.json 的 model）")

    api_key = _read_env(api_key_env)
    hostname = (urlparse(base_url).hostname or "").lower() if base_url else ""
    if not api_key and (hostname == "api.deepseek.com" or hostname.endswith(".deepseek.com")):
        api_key = _read_env("DEEPSEEK_API_KEY")
    if not api_key and api_key_env != "OPENAI_API_KEY":
        api_key = _read_env("OPENAI_API_KEY")
    if base_url and not api_key and not _looks_local(base_url):
        problems.append(f"未找到 API Key；请设置环境变量 {api_key_env}（不要写进 plan 文件或命令历史）")

    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        problems.append("request_timeout 必须是整数秒")
        timeout = 180
    if timeout < 10 or timeout > 1800:
        problems.append("request_timeout 需在 10–1800 秒之间")
    if not isinstance(max_retries, int) or not 1 <= max_retries <= 8:
        problems.append("config.json 的 max_retries 需在 1–8 之间")
        max_retries = 3
    if thinking_raw not in {"auto", "enabled", "disabled"}:
        problems.append("config.json 的 thinking 只能是 auto、enabled 或 disabled")
        thinking_raw = "auto"

    return {
        "base_url": base_url.rstrip("/"),
        "model": model,
        "api_key_env": api_key_env,
        "api_key": api_key,
        "request_timeout": timeout,
        "max_retries": max_retries,
        "thinking": None if thinking_raw == "auto" else thinking_raw,
    }, problems


def resolve_plan_options(
    args: Any, config: dict[str, Any], root: Path, require_provider: bool = True
) -> dict[str, Any]:
    provider, provider_problems = resolve_provider(args, config)
    problems = list(provider_problems) if require_provider else []

    template = str(_setting(args, config, "template", None, "template", DEFAULT_TEMPLATE)).strip()
    if not template:
        problems.append("命名模板不能为空")
    try:
        fields = {field_name for _, field_name, _, _ in string.Formatter().parse(template) if field_name is not None}
    except ValueError as exc:
        problems.append(f"命名模板语法错误：{exc}")
        fields = set()
    unknown = sorted(fields - TEMPLATE_FIELDS)
    if unknown:
        problems.append(f"命名模板包含未知字段：{', '.join(unknown)}")
    if template and ("/" in template or "\\" in template or ".." in template):
        problems.append("命名模板只能生成文件名，不能包含 /、\\ 或 ..；本工具不会移动或重排目录")

    language = str(_setting(args, config, "language", None, "language", "zh")).lower()
    if language not in LANGUAGES:
        problems.append("language 只能是 zh 或 en")

    min_confidence = _setting(args, config, "min_confidence", None, "min_confidence", 0.6)
    try:
        min_confidence = float(min_confidence)
    except (TypeError, ValueError):
        problems.append("min_confidence 必须是 0–1 的数字")
        min_confidence = 0.6
    if not 0 <= min_confidence <= 1:
        problems.append("min_confidence 必须是 0–1 的数字")

    sample_count = _setting(args, config, "sample_count", None, "sample_count", 9)
    try:
        sample_count = int(sample_count)
    except (TypeError, ValueError):
        problems.append("sample_count 必须是 4–12 的整数")
        sample_count = 9
    if not 4 <= sample_count <= 12:
        problems.append("sample_count 需在 4–12 之间（默认 9）")

    date_mode = str(_setting(args, config, "date_mode", None, "date_mode", "auto")).lower()
    if date_mode not in DATE_MODES:
        problems.append(f"date_mode 只能是：{', '.join(DATE_MODES)}")

    sort_mode = str(_setting(args, config, "sort", None, "sort", "name")).lower()
    if sort_mode not in SORTS:
        problems.append(f"sort 只能是：{', '.join(SORTS)}")

    recursive = _setting(args, config, "recursive", None, "recursive", True)
    if not isinstance(recursive, bool):
        problems.append("recursive 必须是布尔值")
        recursive = True

    limit = getattr(args, "limit", None)
    if limit is not None and int(limit) < 1:
        problems.append("limit 必须大于 0")

    raw_project = getattr(args, "project", None)
    if raw_project is None:
        raw_project = config.get("project")
    if raw_project is None:
        raw_project = root.name
    project = clean_optional_field(raw_project, limit=40) or "project"

    if problems:
        raise UserError("配置不完整或不合法：\n- " + "\n- ".join(problems))

    return {
        **provider,
        "template": template,
        "language": language,
        "min_confidence": min_confidence,
        "sample_count": sample_count,
        "date_mode": date_mode,
        "sort": sort_mode,
        "recursive": bool(recursive),
        "limit": int(limit) if limit is not None else None,
        "project": project,
        "refresh": bool(getattr(args, "refresh", False)),
    }
