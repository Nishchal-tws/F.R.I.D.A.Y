"""Repository inspection, .gitignore-aware walking, and stack detection."""
from __future__ import annotations

import fnmatch
import json
from collections import Counter
from pathlib import Path

from app.tools.registry import ToolContext, is_secret_path

DEFAULT_IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "dist",
    "build",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".next",
    ".nuxt",
    "target",
    "out",
}

_EXT_TO_LANGUAGE = {
    ".py": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".cs": "C#",
    ".cpp": "C++",
    ".c": "C",
    ".rb": "Ruby",
    ".php": "PHP",
    ".swift": "Swift",
    ".dart": "Dart",
    ".sql": "SQL",
    ".html": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
    ".md": "Markdown",
    ".json": "JSON",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".toml": "TOML",
    ".sh": "Shell",
    ".ps1": "PowerShell",
}


def load_gitignore_patterns(workspace: Path) -> list[str]:
    """Load simple glob patterns from the workspace root .gitignore."""
    gitignore = workspace / ".gitignore"
    if not gitignore.is_file():
        return []
    patterns: list[str] = []
    for raw in gitignore.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("!"):
            continue
        patterns.append(line.rstrip("/"))
    return patterns


def is_ignored_path(rel_path: Path, patterns: list[str]) -> bool:
    """True when rel_path is inside a default ignored dir or matches .gitignore."""
    parts = rel_path.parts
    if any(part in DEFAULT_IGNORED_DIRS for part in parts):
        return True
    posix = rel_path.as_posix()
    for pat in patterns:
        if "/" in pat:
            if fnmatch.fnmatch(posix, pat.lstrip("/")) or fnmatch.fnmatch(posix, f"{pat.lstrip('/')}/*"):
                return True
        else:
            if any(fnmatch.fnmatch(part, pat) for part in parts):
                return True
    return False


def iter_workspace_files(workspace: Path, *, include_secrets: bool = False):
    """Yield workspace files respecting DEFAULT_IGNORED_DIRS, .gitignore, and secret rules."""
    patterns = load_gitignore_patterns(workspace)
    for path in workspace.rglob("*"):
        if not path.is_file():
            continue
        try:
            rel = path.relative_to(workspace)
        except ValueError:
            continue
        if is_ignored_path(rel, patterns):
            continue
        if not include_secrets and is_secret_path(path):
            continue
        yield path, rel


def detect_stack(ctx: ToolContext) -> str:
    """Detect languages, frameworks, and package managers in the workspace."""
    ws = ctx.workspace
    lang_counts: Counter[str] = Counter()
    total_files = 0
    for _path, rel in iter_workspace_files(ws):
        total_files += 1
        lang = _EXT_TO_LANGUAGE.get(rel.suffix.lower())
        if lang:
            lang_counts[lang] += 1

    package_managers: list[str] = []
    frameworks: list[str] = []

    # Python
    pyproject = ws / "pyproject.toml"
    requirements = ws / "requirements.txt"
    if (ws / "uv.lock").is_file():
        package_managers.append("uv")
    elif (ws / "poetry.lock").is_file():
        package_managers.append("poetry")
    elif (ws / "Pipfile").is_file():
        package_managers.append("pipenv")
    elif pyproject.is_file() or requirements.is_file():
        package_managers.append("pip")

    py_text = ""
    for f in (pyproject, requirements):
        if f.is_file():
            py_text += "\n" + f.read_text(encoding="utf-8", errors="ignore").lower()
    for name, label in (
        ("fastapi", "FastAPI"),
        ("django", "Django"),
        ("flask", "Flask"),
        ("pytest", "pytest"),
        ("sqlalchemy", "SQLAlchemy"),
        ("pydantic", "Pydantic"),
    ):
        if name in py_text:
            frameworks.append(label)

    # Node / JS / TS
    pkg_json = ws / "package.json"
    if (ws / "pnpm-lock.yaml").is_file():
        package_managers.append("pnpm")
    elif (ws / "yarn.lock").is_file():
        package_managers.append("yarn")
    elif (ws / "bun.lockb").is_file() or (ws / "bun.lock").is_file():
        package_managers.append("bun")
    elif (ws / "package-lock.json").is_file() or pkg_json.is_file():
        package_managers.append("npm")

    if pkg_json.is_file():
        try:
            data = json.loads(pkg_json.read_text(encoding="utf-8", errors="ignore"))
            deps = {
                **(data.get("dependencies") or {}),
                **(data.get("devDependencies") or {}),
            }
            for dep, label in (
                ("react", "React"),
                ("next", "Next.js"),
                ("vue", "Vue"),
                ("svelte", "Svelte"),
                ("express", "Express"),
                ("vite", "Vite"),
                ("vitest", "Vitest"),
                ("jest", "Jest"),
                ("tailwindcss", "Tailwind CSS"),
                ("electron", "Electron"),
            ):
                if dep in deps:
                    frameworks.append(label)
        except json.JSONDecodeError:
            pass

    # Go / Rust / Java / .NET
    if (ws / "go.mod").is_file():
        package_managers.append("go")
    if (ws / "Cargo.toml").is_file():
        package_managers.append("cargo")
    if (ws / "pom.xml").is_file():
        package_managers.append("maven")
    if (ws / "build.gradle").is_file() or (ws / "build.gradle.kts").is_file():
        package_managers.append("gradle")
    if any(ws.glob("*.csproj")) or any(ws.glob("*.sln")):
        package_managers.append("dotnet")

    result = {
        "total_files": total_files,
        "languages": [{"language": lang, "files": count} for lang, count in lang_counts.most_common(10)],
        "frameworks": sorted(set(frameworks)),
        "package_managers": sorted(set(package_managers)),
    }
    return json.dumps(result, indent=2)


def repo_overview(ctx: ToolContext, max_depth: int = 2) -> str:
    """Return a concise overview of the repository: top-level tree + stack summary."""
    ws = ctx.workspace
    patterns = load_gitignore_patterns(ws)
    max_depth = max(1, min(int(max_depth), 4))
    lines: list[str] = []

    def walk(directory: Path, depth: int) -> None:
        if depth > max_depth or len(lines) >= 200:
            return
        try:
            entries = sorted(directory.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        for entry in entries:
            rel = entry.relative_to(ws)
            if is_ignored_path(rel, patterns):
                continue
            indent = "  " * (depth - 1)
            prefix = "[DIR] " if entry.is_dir() else "[FILE]"
            lines.append(f"{indent}{prefix} {rel.as_posix()}")
            if len(lines) >= 200:
                return
            if entry.is_dir() and depth < max_depth:
                walk(entry, depth + 1)

    walk(ws, 1)
    stack = json.loads(detect_stack(ctx))
    summary = [
        f"Workspace: {ws.name}",
        f"Files: {stack['total_files']}",
        f"Languages: {', '.join(item['language'] for item in stack['languages']) or 'unknown'}",
        f"Frameworks: {', '.join(stack['frameworks']) or 'none detected'}",
        f"Package managers: {', '.join(stack['package_managers']) or 'none detected'}",
        "",
        "Tree:",
        *(lines or ["(empty)"]),
    ]
    return "\n".join(summary)
