from __future__ import annotations
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

@dataclass
class ToolContext:
    '''
    @author : Nischal
    @since: 23 Sept 2026
    '''
    workspace: Path
    max_file_bytes: int
    shell_timeout_seconds: int

class ToolError(RuntimeError):
     '''
        @author : Nischal
        @since: 23 Sept 2026
    '''
     def __init__(self,message:str):
         super().__init__(f"Tool Error: {message}")

def _safe_path(ctx: ToolContext, relative_path: str) -> Path:
    candidate = (ctx.workspace / relative_path).resolve()
    try:
        candidate.relative_to(ctx.workspace)
    except ValueError as exc:
        raise ToolError("Path escapes the configured FRIDAY workspace.") from exc
    return candidate

# Files whose contents must never be read, written, or searched by a tool.
# ".env.example" and similar templates contain no real secrets and stay allowed.
_SECRET_BASENAMES = {
    ".env",
    "credentials",
    "credentials.json",
    ".git-credentials",
    "secrets.json",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
}
_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".kdbx")
_ENV_TEMPLATE_NAMES = {".env.example", ".env.sample", ".env.template", ".env.dist"}


def is_secret_path(path: str | Path) -> bool:
    """True when a workspace-relative path names a file that may hold secrets."""
    raw_name = Path(str(path)).name.lower()
    # Strip Windows NTFS Alternate Data Stream suffixes (e.g. ".env:stream").
    name = raw_name.split(":", 1)[0]
    if name in _ENV_TEMPLATE_NAMES:
        return False
    if name == ".env" or name.startswith(".env."):
        return True
    if name in _SECRET_BASENAMES:
        return True
    if name.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")) and not name.endswith(".pub"):
        return True
    return name.endswith(_SECRET_SUFFIXES)


def shell_environment() -> dict[str, str]:
    """Environment passed to run_shell, with API keys and other secrets removed.

    FRIDAY holds provider API keys (ANTHROPIC_API_KEY, OPENAI_API_KEY, ...) in its
    own process environment. A shell command must never inherit them: a command
    has no legitimate need to read FRIDAY's keys, and the model must not reach them.
    """
    sensitive_suffixes = ("_API_KEY", "_APIKEY", "_TOKEN", "_SECRET", "_PASSWORD", "_PASSWD", "_PIN")
    scrubbed: dict[str, str] = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if upper in {"DB_URL", "DATABASE_URL"} or upper.endswith(sensitive_suffixes):
            continue
        scrubbed[key] = value
    return scrubbed

def list_files(ctx: ToolContext, path: str = ".") -> str:
    target = _safe_path(ctx, path)
    if not target.is_dir():
        raise ToolError(f"Not a directory: {path}")
    ignored = {".git", ".venv", "node_modules", "__pycache__", "dist", "build"}
    rows = []
    for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        if item.name in ignored:
            continue
        rows.append(f"{'[DIR]' if item.is_dir() else '[FILE]'} {item.relative_to(ctx.workspace)}")
    return "\n".join(rows[:500]) or "(empty)"

def read_file(ctx: ToolContext, path: str) -> str:
    if is_secret_path(path):
        raise ToolError(f"Refusing to read secret file: {path}")
    target = _safe_path(ctx, path)
    if is_secret_path(target):
        raise ToolError(f"Refusing to read secret file: {path}")
    if not target.is_file():
        raise ToolError(f"File does not exist: {path}")
    if target.stat().st_size > ctx.max_file_bytes:
        raise ToolError("File exceeds configured size limit.")
    return target.read_text(encoding="utf-8", errors="replace")

def search_code(ctx: ToolContext, query: str) -> str:
    ignored = {".git", ".venv", "node_modules", "__pycache__", "dist", "build"}
    matches = []
    needle = query.lower()
    for path in ctx.workspace.rglob("*"):
        if not path.is_file() or any(p in ignored for p in path.parts):
            continue
        if is_secret_path(path.name):
            continue
        try:
            if path.stat().st_size > ctx.max_file_bytes:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if needle in line.lower():
                matches.append(f"{path.relative_to(ctx.workspace)}:{n}: {line[:300]}")
                if len(matches) >= 200:
                    return "\n".join(matches)
    return "\n".join(matches) or "(no matches)"

def git_status(ctx: ToolContext) -> str:
    r = subprocess.run(["git", "status", "--short", "--branch"], cwd=ctx.workspace,
                       capture_output=True, text=True, timeout=ctx.shell_timeout_seconds)
    return (r.stdout + r.stderr).strip() or "(clean)"

def _filter_secret_diff(diff_text: str) -> str:
    """Remove diff sections for files that match is_secret_path."""
    if not diff_text:
        return diff_text
    kept: list[str] = []
    skip = False
    for line in diff_text.splitlines(keepends=True):
        if line.startswith("diff --git "):
            parts = line.strip().split()
            paths = [p[2:] if p.startswith(("a/", "b/")) else p for p in parts[2:4]]
            skip = any(is_secret_path(p) for p in paths)
            if skip:
                kept.append(f"diff --git [redacted secret file]\n")
                continue
        if not skip:
            kept.append(line)
    return "".join(kept)


def git_diff(ctx: ToolContext) -> str:
    r = subprocess.run(["git", "diff", "--", "."], cwd=ctx.workspace,
                       capture_output=True, text=True, timeout=ctx.shell_timeout_seconds)
    filtered = _filter_secret_diff(r.stdout)
    return filtered[-20000:] or "(no diff)"

def write_file(ctx: ToolContext, path: str, content: str) -> str:
    if is_secret_path(path):
        raise ToolError(f"Refusing to write secret file: {path}")
    target = _safe_path(ctx, path)
    if is_secret_path(target):
        raise ToolError(f"Refusing to write secret file: {path}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return f"Wrote {target.relative_to(ctx.workspace)}"

def run_shell(ctx: ToolContext, command: str) -> str:
    from app.tools.process_runner import run_command_sync

    return run_command_sync(
        command,
        cwd=ctx.workspace,
        timeout=ctx.shell_timeout_seconds,
        env=shell_environment(),
        shell=True,
    )

from app.tools.repo import detect_stack, repo_overview
from app.tools.files import create_file, delete_file, edit_file, rename_file
from app.tools.dev import detect_dev_commands, list_dev_processes, run_build, run_lint, run_tests
from app.tools.git_tools import (
    git_blame,
    git_branches,
    git_checkout,
    git_commit,
    git_log,
    git_merge,
    git_pull,
    git_push,
    git_rebase,
    git_reset,
    git_show,
    git_stage,
)
from app.tools.index import index_workspace, search_index
from app.tools.github_tools import (
    gh_comment_issue,
    gh_create_issue,
    gh_create_pr,
    gh_get_issue,
    gh_get_pr,
    gh_list_issues,
    gh_list_prs,
    gh_list_runs,
    gh_repo_info,
    gh_review_pr,
)

TOOL_DEFINITIONS = [
    # Core / M1: Repository inspection
    {"type":"function","function":{"name":"list_files","description":"List files and directories inside the workspace.","parameters":{"type":"object","properties":{"path":{"type":"string"}},"required":["path"]}}},
    {"type":"function","function":{"name":"read_file","description":"Read a source/config file inside the workspace.","parameters":{"type":"object","properties":{"path":{"type":"string"}},"required":["path"]}}},
    {"type":"function","function":{"name":"search_code","description":"Search source code for text inside the workspace.","parameters":{"type":"object","properties":{"query":{"type":"string"}},"required":["query"]}}},
    {"type":"function","function":{"name":"repo_overview","description":"Get a repository overview: directory tree (.gitignore-aware) and detected stack.","parameters":{"type":"object","properties":{"max_depth":{"type":"integer"}}}}},
    {"type":"function","function":{"name":"detect_stack","description":"Detect languages, frameworks, and package managers in the workspace.","parameters":{"type":"object","properties":{}}}},
    # M3: File mutations
    {"type":"function","function":{"name":"write_file","description":"Write or replace a file inside the workspace.","parameters":{"type":"object","properties":{"path":{"type":"string"},"content":{"type":"string"}},"required":["path","content"]}}},
    {"type":"function","function":{"name":"create_file","description":"Create a new file inside the workspace and return a unified diff.","parameters":{"type":"object","properties":{"path":{"type":"string"},"content":{"type":"string"},"overwrite":{"type":"boolean"}},"required":["path","content"]}}},
    {"type":"function","function":{"name":"edit_file","description":"Replace an exact text snippet in an existing file and return a unified diff.","parameters":{"type":"object","properties":{"path":{"type":"string"},"old_text":{"type":"string"},"new_text":{"type":"string"},"replace_all":{"type":"boolean"}},"required":["path","old_text","new_text"]}}},
    {"type":"function","function":{"name":"rename_file","description":"Rename or move a file inside the workspace.","parameters":{"type":"object","properties":{"source":{"type":"string"},"destination":{"type":"string"}},"required":["source","destination"]}}},
    {"type":"function","function":{"name":"delete_file","description":"Delete a file inside the workspace (requires approval).","parameters":{"type":"object","properties":{"path":{"type":"string"}},"required":["path"]}}},
    # M2: Developer commands & processes
    {"type":"function","function":{"name":"run_shell","description":"Run a development command in the workspace.","parameters":{"type":"object","properties":{"command":{"type":"string"}},"required":["command"]}}},
    {"type":"function","function":{"name":"detect_dev_commands","description":"Detect test, lint, and build commands for this workspace.","parameters":{"type":"object","properties":{}}}},
    {"type":"function","function":{"name":"run_tests","description":"Run the workspace test suite (auto-detected if command is omitted).","parameters":{"type":"object","properties":{"command":{"type":"string"}}}}},
    {"type":"function","function":{"name":"run_lint","description":"Run the workspace linter (auto-detected if command is omitted).","parameters":{"type":"object","properties":{"command":{"type":"string"}}}}},
    {"type":"function","function":{"name":"run_build","description":"Run the workspace build (auto-detected if command is omitted).","parameters":{"type":"object","properties":{"command":{"type":"string"}}}}},
    {"type":"function","function":{"name":"list_dev_processes","description":"List running developer processes (python, node, uvicorn, pytest, etc.).","parameters":{"type":"object","properties":{}}}},
    # M4: Git
    {"type":"function","function":{"name":"git_status","description":"Get git branch and working tree status.","parameters":{"type":"object","properties":{}}}},
    {"type":"function","function":{"name":"git_diff","description":"Get current git diff.","parameters":{"type":"object","properties":{}}}},
    {"type":"function","function":{"name":"git_log","description":"Show recent git commits.","parameters":{"type":"object","properties":{"limit":{"type":"integer"}}}}},
    {"type":"function","function":{"name":"git_show","description":"Show a git commit summary and patch.","parameters":{"type":"object","properties":{"ref":{"type":"string"}}}}},
    {"type":"function","function":{"name":"git_branches","description":"List local and remote git branches.","parameters":{"type":"object","properties":{}}}},
    {"type":"function","function":{"name":"git_blame","description":"Show git blame for a line range in a file.","parameters":{"type":"object","properties":{"path":{"type":"string"},"start_line":{"type":"integer"},"end_line":{"type":"integer"}},"required":["path"]}}},
    {"type":"function","function":{"name":"git_stage","description":"Stage files for commit.","parameters":{"type":"object","properties":{"paths":{"type":"string"}}}}},
    {"type":"function","function":{"name":"git_commit","description":"Create a git commit with the staged changes.","parameters":{"type":"object","properties":{"message":{"type":"string"}},"required":["message"]}}},
    {"type":"function","function":{"name":"git_checkout","description":"Switch to or create a git branch.","parameters":{"type":"object","properties":{"branch":{"type":"string"},"create":{"type":"boolean"}},"required":["branch"]}}},
    {"type":"function","function":{"name":"git_push","description":"Push commits to a git remote.","parameters":{"type":"object","properties":{"remote":{"type":"string"},"branch":{"type":"string"},"force":{"type":"boolean"}}}}},
    {"type":"function","function":{"name":"git_pull","description":"Pull commits from a git remote.","parameters":{"type":"object","properties":{"remote":{"type":"string"},"branch":{"type":"string"}}}}},
    {"type":"function","function":{"name":"git_merge","description":"Merge a branch into the current branch.","parameters":{"type":"object","properties":{"branch":{"type":"string"}},"required":["branch"]}}},
    {"type":"function","function":{"name":"git_rebase","description":"Rebase the current branch onto another ref.","parameters":{"type":"object","properties":{"onto":{"type":"string"}},"required":["onto"]}}},
    {"type":"function","function":{"name":"git_reset","description":"Reset the current branch to a ref (soft, mixed, or hard).","parameters":{"type":"object","properties":{"mode":{"type":"string"},"ref":{"type":"string"}}}}},
    # M6: Repository indexing
    {"type":"function","function":{"name":"index_workspace","description":"Build or incrementally update the workspace symbol & keyword index.","parameters":{"type":"object","properties":{}}}},
    {"type":"function","function":{"name":"search_index","description":"Find the most relevant workspace files and symbols for a query.","parameters":{"type":"object","properties":{"query":{"type":"string"},"top_k":{"type":"integer"}},"required":["query"]}}},
    # M5: GitHub
    {"type":"function","function":{"name":"gh_repo_info","description":"Get GitHub repository metadata via gh CLI.","parameters":{"type":"object","properties":{}}}},
    {"type":"function","function":{"name":"gh_list_issues","description":"List GitHub issues.","parameters":{"type":"object","properties":{"state":{"type":"string"},"limit":{"type":"integer"}}}}},
    {"type":"function","function":{"name":"gh_get_issue","description":"Get details and comments for a GitHub issue.","parameters":{"type":"object","properties":{"number":{"type":"integer"}},"required":["number"]}}},
    {"type":"function","function":{"name":"gh_list_prs","description":"List GitHub pull requests.","parameters":{"type":"object","properties":{"state":{"type":"string"},"limit":{"type":"integer"}}}}},
    {"type":"function","function":{"name":"gh_get_pr","description":"Get details, reviews, and comments for a GitHub pull request.","parameters":{"type":"object","properties":{"number":{"type":"integer"}},"required":["number"]}}},
    {"type":"function","function":{"name":"gh_list_runs","description":"List recent GitHub Actions workflow runs.","parameters":{"type":"object","properties":{"limit":{"type":"integer"}}}}},
    {"type":"function","function":{"name":"gh_create_issue","description":"Create a GitHub issue (requires approval).","parameters":{"type":"object","properties":{"title":{"type":"string"},"body":{"type":"string"}},"required":["title"]}}},
    {"type":"function","function":{"name":"gh_comment_issue","description":"Comment on a GitHub issue or PR (requires approval).","parameters":{"type":"object","properties":{"number":{"type":"integer"},"body":{"type":"string"}},"required":["number","body"]}}},
    {"type":"function","function":{"name":"gh_create_pr","description":"Create a GitHub pull request (requires approval).","parameters":{"type":"object","properties":{"title":{"type":"string"},"body":{"type":"string"},"base":{"type":"string"}},"required":["title"]}}},
    {"type":"function","function":{"name":"gh_review_pr","description":"Submit a review on a GitHub pull request (requires approval).","parameters":{"type":"object","properties":{"number":{"type":"integer"},"event":{"type":"string"},"body":{"type":"string"}},"required":["number"]}}},
    # PC worker tools
    {"type":"function","function":{"name":"pc_list_processes","description":"List process names and process IDs from the connected Windows PC worker.","parameters":{"type":"object","properties":{}}}},
    {"type":"function","function":{"name":"pc_list_windows","description":"List visible application windows from the connected Windows PC worker.","parameters":{"type":"object","properties":{}}}},
    {"type":"function","function":{"name":"pc_list_apps","description":"Discover apps registered in the connected Windows user's Start Menu app catalog, including installed browsers that are registered there. Returns app names and exact app IDs for pc_open_app.","parameters":{"type":"object","properties":{}}}},
    {"type":"function","function":{"name":"pc_open_app","description":"Open an app by an exact app_id returned from pc_list_apps. App launches require user approval.","parameters":{"type":"object","properties":{"app_id":{"type":"string"}},"required":["app_id"]}}},
]

TOOL_FUNCTIONS = {
    "list_files": list_files,
    "read_file": read_file,
    "search_code": search_code,
    "repo_overview": repo_overview,
    "detect_stack": detect_stack,
    "write_file": write_file,
    "create_file": create_file,
    "edit_file": edit_file,
    "rename_file": rename_file,
    "delete_file": delete_file,
    "run_shell": run_shell,
    "detect_dev_commands": detect_dev_commands,
    "run_tests": run_tests,
    "run_lint": run_lint,
    "run_build": run_build,
    "list_dev_processes": list_dev_processes,
    "git_status": git_status,
    "git_diff": git_diff,
    "git_log": git_log,
    "git_show": git_show,
    "git_branches": git_branches,
    "git_blame": git_blame,
    "git_stage": git_stage,
    "git_commit": git_commit,
    "git_checkout": git_checkout,
    "git_push": git_push,
    "git_pull": git_pull,
    "git_merge": git_merge,
    "git_rebase": git_rebase,
    "git_reset": git_reset,
    "index_workspace": index_workspace,
    "search_index": search_index,
    "gh_repo_info": gh_repo_info,
    "gh_list_issues": gh_list_issues,
    "gh_get_issue": gh_get_issue,
    "gh_list_prs": gh_list_prs,
    "gh_get_pr": gh_get_pr,
    "gh_list_runs": gh_list_runs,
    "gh_create_issue": gh_create_issue,
    "gh_comment_issue": gh_comment_issue,
    "gh_create_pr": gh_create_pr,
    "gh_review_pr": gh_review_pr,
}


def select_tools_for_message(user_message: str) -> list[dict]:
    """Select relevant tool groups for a turn to keep local model prompts compact."""
    text = (user_message or "").lower()
    core = {
        "list_files", "read_file", "search_code", "repo_overview", "detect_stack",
        "write_file", "create_file", "edit_file", "rename_file", "delete_file",
        "run_shell", "search_index", "index_workspace",
    }
    selected = set(core)
    if any(k in text for k in ("test", "lint", "build", "pytest", "ruff", "npm", "process", "running")):
        selected.update({"detect_dev_commands", "run_tests", "run_lint", "run_build", "list_dev_processes"})
    if any(k in text for k in ("git", "commit", "branch", "diff", "status", "push", "pull", "merge", "rebase", "reset", "blame", "log")):
        selected.update({
            "git_status", "git_diff", "git_log", "git_show", "git_branches", "git_blame",
            "git_stage", "git_commit", "git_checkout", "git_push", "git_pull", "git_merge", "git_rebase", "git_reset",
        })
    if any(k in text for k in ("github", "issue", "pr", "pull request", "review", "action", "workflow", "ci", "gh ")):
        selected.update({
            "gh_repo_info", "gh_list_issues", "gh_get_issue", "gh_list_prs", "gh_get_pr",
            "gh_list_runs", "gh_create_issue", "gh_comment_issue", "gh_create_pr", "gh_review_pr",
        })
    if any(k in text for k in ("open", "launch", "app", "window", "chrome", "browser", "notepad", "pc", "desktop", "process")):
        selected.update({"pc_list_processes", "pc_list_windows", "pc_list_apps", "pc_open_app"})
    return [t for t in TOOL_DEFINITIONS if t["function"]["name"] in selected]
