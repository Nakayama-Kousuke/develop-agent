"""Ask a project's assigned Agent to write the previous day's HTML daily report of each task."""

import json
import re
import tempfile
from datetime import date, datetime, time as day_time, timedelta
from pathlib import Path

from app.agent import cli_error, claude_command
from app.agent_stream import run_streamed
from app.claude_response import read_claude_response
from app.home import HomeProject, read_agent_settings, task_summaries
from app.memos import home_dir, list_memos
from app.nightly import record_path
from app.record_index import JAPAN_TIME
from app.storage import list_tasks, task_dir


DOCUMENT_SKILL = Path(__file__).resolve().parent.parent / ".codex" / "skills" / "document-writing"
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {"summary": {"type": "string"}, "html": {"type": "string"}},
    "required": ["summary", "html"],
    "additionalProperties": False,
}
SCRIPT_TAG = re.compile(r"<script\b[^>]*>.*?</script\s*>|<script\b[^>]*/?>", re.IGNORECASE | re.DOTALL)


def report_day(slot: datetime) -> date:
    """Return the Japan-time day before the morning slot, which the report covers."""
    return slot.astimezone(JAPAN_TIME).date() - timedelta(days=1)


def changed_on(tasks: list[dict], day: date) -> list[dict]:
    """Return tasks whose updated_at falls within day from 0:00 to 24:00 Japan time."""
    start = datetime.combine(day, day_time(), JAPAN_TIME)
    end = start + timedelta(days=1)
    return [task for task in tasks if start <= datetime.fromisoformat(task["updated_at"]) < end]


def report_path(tasks_root: Path, day: date, task_id: str) -> Path:
    """Return the daily report HTML path of task_id for day under tasks_root."""
    return home_dir(tasks_root) / "daily-reports" / f"{day:%Y-%m-%d}" / f"{task_id}.html"


def report_prompt(project: HomeProject, day: date, task: dict, night_entries: list[dict], memos: list[dict], output: Path) -> str:
    """Return the Agent prompt for the report of one task on day from its night run entries and linked memos."""
    directory = task_dir(project.tasks_root, task["id"])
    parent = f"、親タスク: {task['parent_title']}" if task.get("parent_title") else ""
    linked = [f"- {memo['title']}: {memo['body'].strip()[:300]}" for memo in memos if memo.get("task_id") == task["id"]]
    return (
        f"日本語で作業してください。研究開発タスク「{task['title']}」の日報を 1 つの HTML 文書として作成します。この日報はこのタスクだけを扱い、ほかのタスクには触れません。\n"
        f"最初に {DOCUMENT_SKILL / 'SKILL.md'} を読み、読者（このプロジェクトの担当者）が朝に要点をつかめる構成を設計してから書いてください。"
        "結論と要対応事項を上部に置き、この日の進捗・結果・次の行動を短く示してください。"
        "文字だけの文書を避け、進捗の流れ図や状態の比較をインライン SVG や表で示してください。\n"
        "HTML は <!doctype html> から始まる自己完結した文書にし、<script>、外部の CSS・画像・フォントは使わないでください。"
        "スタイルは <style> に最小限で書き、白い背景で読みやすい配色にしてください。\n"
        "ファイルやコード、Git は変更せず、必要な記録だけを読んでください。"
        "完成した HTML 全体を JSON の html に、1〜2 文の要約を summary に入れて返してください。"
        f"GUI がそれを {output} に保存します。\n"
        f"プロジェクト: {project.name}（{project.root}）\n対象日: {day:%Y-%m-%d}（日本時間 0:00–24:00）\n"
        f"タスク: {task['title']}（ID {task['id']}、状態: {task['display_status']['label']} / {task['display_status']['detail']}、更新 {task['updated_at']}{parent}）\n"
        f"記録: {directory}（計画は plan.html、無ければ plan.md。レポートは reports/、会話は chat_plan.json と chat_result.json）\n"
        f"このタスクの、対象日の夜（翌日 0:00）の自動実行記録:\n{json.dumps(night_entries, ensure_ascii=False, indent=2) if night_entries else 'なし'}\n"
        f"このタスクに結び付いたメモ:\n{chr(10).join(linked) or '- なし'}\n"
    )


def generate_report(project: HomeProject, prompt: str, day: date, task_id: str) -> dict:
    """Run the project's assigned Agent CLI read-only with prompt and return its summary and script-free HTML."""
    settings = read_agent_settings(project.tasks_root)
    provider, model = settings["provider"], settings["model"]
    cli = project.agent.cli_paths[provider]
    if not cli:
        raise ValueError(f"{provider} CLI is not installed")
    workdir = home_dir(project.tasks_root)
    workdir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        schema_path = Path(temporary) / "daily-report.schema.json"
        schema_path.write_text(json.dumps(RESPONSE_SCHEMA), encoding="utf-8")
        output_path = Path(temporary) / "answer.json"
        if provider == "codex":
            command = [cli, "exec", "--json", "--output-last-message", str(output_path), "--cd", str(workdir), "--output-schema", str(schema_path), "--sandbox", "read-only"]
            command += ["--model", model] if model else []
            command += ["-"]
        else:
            command = claude_command(cli, model, schema_path, [project.root, project.tasks_root, DOCUMENT_SKILL], "workspace-write")
            command += ["--disallowedTools", "Edit", "Write", "NotebookEdit"]
        result = run_streamed(command, prompt, workdir, provider, lambda activity: None, None, project.agent.process_env)
        if provider == "codex":
            if result.returncode != 0 or not output_path.exists():
                raise RuntimeError((cli_error(result.stdout) or result.stderr or "codex CLI failed")[-1200:])
            response = json.loads(output_path.read_text(encoding="utf-8"))
        else:
            response = read_claude_response(result, workdir / "diagnostics" / f"daily-report-{day:%Y-%m-%d}-{task_id}.json", cli_error(result.stdout))
    if not isinstance(response.get("html"), str) or not response["html"].strip():
        raise ValueError("Agent returned no daily report HTML")
    return {"summary": str(response.get("summary", "")), "html": SCRIPT_TAG.sub("", response["html"])}


def run_daily_report(project: HomeProject, slot: datetime, poll: float = 5) -> list[Path]:
    """Write one report per task updated on the day before slot or run by that night's automation; return the report paths (an error for any failed task is raised after the others are written)."""
    day = report_day(slot)
    night_path = record_path(project.tasks_root, slot)
    night = json.loads(night_path.read_text(encoding="utf-8")) if night_path.exists() else {}
    night_entries: dict[str, list[dict]] = {}
    for entry in night.get("entries", []):
        if entry.get("task_id"):
            night_entries.setdefault(entry["task_id"], []).append(entry)
    ids = {task["id"] for task in changed_on(list_tasks(project.tasks_root), day)} | set(night_entries)
    with project.agent.lock:
        active = set(project.agent.active_tasks)
    tasks = [task for task in task_summaries(project.tasks_root, active) if task["id"] in ids]
    memos = list_memos(project.tasks_root)
    paths, errors = [], []
    for task in tasks:
        output = report_path(project.tasks_root, day, task["id"])
        try:
            report = generate_report(project, report_prompt(project, day, task, night_entries.get(task["id"], []), memos, output), day, task["id"])
        except (OSError, RuntimeError, ValueError) as error:
            errors.append(f"{task['title']}: {error}")
            continue
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(report["html"], encoding="utf-8")
        output.with_suffix(".json").write_text(json.dumps({"title": task["title"], "summary": report["summary"], "created_at": datetime.now(JAPAN_TIME).isoformat()}, ensure_ascii=False), encoding="utf-8")
        paths.append(output)
    if errors:
        raise RuntimeError(f"{len(errors)} 件のタスクの日報を作れませんでした（作成済み {len(paths)} 件）: " + " / ".join(errors))
    return paths
