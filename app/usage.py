"""Read subscription usage windows for Codex (GPT) and Claude Code."""

import json
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path


CODEX_SESSIONS = Path.home() / ".codex" / "sessions"
STORE: Path | None = None
TAIL_BYTES = 400_000
REFRESH_MIN_SECONDS = 30
CODEX_WINDOWS = {300: ("five_hour", "5時間"), 10080: ("weekly", "週")}
CLAUDE_WINDOWS = {"five_hour": "5時間", "seven_day": "週"}
lock = threading.Lock()


def window(window_id: str, label: str, used_percent: float, resets_at: float | None, now: float) -> dict:
    """Return one display window from its id, label, used percent, reset time (epoch seconds), and the current time."""
    return {"id": window_id, "label": label, "used_percent": round(float(used_percent), 1), "resets_at": resets_at, "expired": bool(resets_at and resets_at < now)}


def last_rate_limits(path: Path) -> tuple[str, dict] | None:
    """Return the timestamp and rate limits of the last token_count event in the tail of a Codex rollout file, or None."""
    with path.open("rb") as source:
        source.seek(0, 2)
        source.seek(max(0, source.tell() - TAIL_BYTES))
        lines = source.read().decode("utf-8", errors="ignore").splitlines()
    for line in reversed(lines):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        payload = event.get("payload") if isinstance(event, dict) else None
        if event.get("type") == "event_msg" and isinstance(payload, dict) and payload.get("type") == "token_count" and isinstance(payload.get("rate_limits"), dict):
            return event.get("timestamp", ""), payload["rate_limits"]
    return None


def read_codex_usage(root: Path | None = None, now: float | None = None) -> dict | None:
    """Return the latest Codex plan and rate-limit windows recorded under root (default ~/.codex/sessions), or None when none exist."""
    root = root or CODEX_SESSIONS
    now = time.time() if now is None else now
    if not root.is_dir():
        return None
    files = sorted(root.glob("*/*/*/rollout-*.jsonl"), key=lambda path: path.stat().st_mtime, reverse=True)[:8]
    for path in files:
        found = last_rate_limits(path)
        if not found:
            continue
        observed_at, limits = found
        windows = []
        for key in ("primary", "secondary"):
            item = limits.get(key)
            if isinstance(item, dict) and isinstance(item.get("used_percent"), (int, float)):
                window_id, label = CODEX_WINDOWS.get(item.get("window_minutes"), (key, f"{item.get('window_minutes', '?')}分"))
                windows.append(window(window_id, label, item["used_percent"], item.get("resets_at"), now))
        if windows:
            return {"plan": limits.get("plan_type"), "observed_at": observed_at, "windows": windows}
    return None


def percent(value: float) -> float:
    """Return a Claude utilization (a fraction up to 1, or already a percent) as a percent."""
    return value * 100 if value <= 1 else value


def parse_claude_event(event: dict) -> dict[str, dict]:
    """Return the used percent, reset time, and status per window from one Claude rate_limit_event, or an empty dict."""
    info = event.get("rate_limit_info") if isinstance(event, dict) else None
    if not isinstance(info, dict):
        return {}
    found = {}
    unified = info.get("unifiedWindows") if isinstance(info.get("unifiedWindows"), dict) else {}
    for name in CLAUDE_WINDOWS:
        item = unified.get(name)
        if isinstance(item, dict) and isinstance(item.get("utilization"), (int, float)):
            found[name] = {"used_percent": percent(item["utilization"]), "resets_at": item.get("resetsAt"), "status": item.get("status")}
    if not found and info.get("rateLimitType") in CLAUDE_WINDOWS and isinstance(info.get("utilization"), (int, float)):
        found[info["rateLimitType"]] = {"used_percent": percent(info["utilization"]), "resets_at": info.get("resetsAt"), "status": info.get("status")}
    return found


def claude_file() -> Path | None:
    """Return the file that stores the last Claude reading, or None when no store is configured."""
    return STORE / "claude-usage.json" if STORE else None


def record_claude_event(event: dict, now: float | None = None) -> None:
    """Merge the windows of a Claude rate_limit_event into the saved reading; return nothing (ignored without a store or windows)."""
    path = claude_file()
    if path is None or not isinstance(event, dict) or event.get("type") != "rate_limit_event":
        return
    found = parse_claude_event(event)
    if not found:
        return
    now = time.time() if now is None else now
    with lock:
        try:
            saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except (OSError, json.JSONDecodeError):
            saved = {}
        merged = {**saved.get("windows", {}), **found}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"observed_at": datetime.fromtimestamp(now, timezone.utc).isoformat(), "windows": merged}, ensure_ascii=False), encoding="utf-8")


def read_claude_usage(now: float | None = None) -> dict | None:
    """Return the saved Claude windows with their observation time, or None when nothing has been read yet."""
    path = claude_file()
    if path is None or not path.exists():
        return None
    now = time.time() if now is None else now
    saved = json.loads(path.read_text(encoding="utf-8"))
    windows = [window(name, label, saved["windows"][name]["used_percent"], saved["windows"][name].get("resets_at"), now) for name, label in CLAUDE_WINDOWS.items() if name in saved.get("windows", {})]
    return {"plan": None, "observed_at": saved["observed_at"], "windows": windows} if windows else None


def refresh_claude_usage(cli_path: str, now: float | None = None) -> dict | None:
    """Read the Claude windows with one minimal Haiku call (skipped within 30 seconds of the last reading); return the usage."""
    if STORE is None:
        raise RuntimeError("使用量の保存先が設定されていません")
    now = time.time() if now is None else now
    current = read_claude_usage(now)
    if current and now - datetime.fromisoformat(current["observed_at"]).timestamp() < REFRESH_MIN_SECONDS:
        return current
    with tempfile.TemporaryDirectory() as directory:
        result = subprocess.run([cli_path, "--print", "--output-format", "stream-json", "--verbose", "--model", "haiku"], input="OK とだけ返してください。", capture_output=True, text=True, cwd=directory, timeout=120)
    for line in result.stdout.splitlines():
        try:
            record_claude_event(json.loads(line), now)
        except json.JSONDecodeError:
            continue
    usage = read_claude_usage(now)
    if usage is None:
        raise RuntimeError((result.stderr or result.stdout)[-300:] or "Claude から使用量を取得できませんでした")
    return usage
