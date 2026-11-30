"""Collects a compact snapshot of the target repository for the model.

The model needs to *see* the project to propose a sensible next step, but a
whole repo can be huge. We send: the file tree, the roadmap (if any), the
bot's own change history (so it doesn't repeat itself), and as many source
files as fit in a character budget, smallest/most-central first.
"""
from __future__ import annotations

from pathlib import Path

SKIP_DIRS = {
    ".git", "node_modules", "venv", ".venv", "__pycache__", "dist", "build",
    ".next", ".mypy_cache", ".pytest_cache", "coverage", "target", ".idea", ".vscode",
}
TEXT_SUFFIXES = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".json", ".md", ".toml", ".yaml", ".yml",
    ".html", ".css", ".scss", ".go", ".rs", ".java", ".kt", ".rb", ".php", ".cs",
    ".sh", ".txt", ".cfg", ".ini", ".sql", ".vue", ".svelte", ".c", ".h", ".cpp",
}
SKIP_FILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock"}
MAX_FILE_CHARS = 40_000
HISTORY_FILE = ".commitpilot/HISTORY.md"


def iter_files(root: Path):
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if path.is_file():
            yield rel


def build_context(root: Path, roadmap_file: str, budget: int) -> str:
    files = list(iter_files(root))
    parts: list[str] = ["## File tree", "\n".join(str(f) for f in files) or "(empty repository)"]

    roadmap = root / roadmap_file
    if roadmap.is_file():
        parts += [f"## Roadmap ({roadmap_file})", roadmap.read_text(errors="replace")[:20_000]]

    history = root / HISTORY_FILE
    if history.is_file():
        # Only the most recent entries matter for "don't repeat yourself".
        parts += ["## Previous CommitPilot changes (most recent last)",
                  history.read_text(errors="replace")[-15_000:]]

    used = sum(len(p) for p in parts)
    candidates = [
        f for f in files
        if f.suffix.lower() in TEXT_SUFFIXES and f.name not in SKIP_FILES and str(f) != HISTORY_FILE
    ]
    # Prefer shallow files (entry points, configs) and then smaller files.
    candidates.sort(key=lambda f: (len(f.parts), (root / f).stat().st_size))

    parts.append("## Source files")
    skipped = []
    for rel in candidates:
        text = (root / rel).read_text(errors="replace")
        if len(text) > MAX_FILE_CHARS:
            skipped.append(str(rel))
            continue
        block = f"### {rel}\n```\n{text}\n```"
        if used + len(block) > budget:
            skipped.append(str(rel))
            continue
        parts.append(block)
        used += len(block)
    if skipped:
        parts.append("(Not shown for size reasons: " + ", ".join(skipped[:50]) + ")")
    return "\n\n".join(parts)
