"""Generate the standalone GitHub Action repository (embeddedos-org/esyncbridge-action) from this monorepo.

GitHub Marketplace lists an action from a public repository that has a single action.yml at its root, and
recommends the repository contain only what the action needs. This monorepo stays the canonical source; this
script copies packages/github_action/ plus the esyncbridge_core package into a clean tree and records the exact
source commit and a sha256 of every file in PROVENANCE.json. The output is deterministic for a given commit.

    python scripts/build_action_dist.py [--out dist/github-action] [--commit SHA]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "packages", "github_action")
SOURCE_REPO = "https://github.com/embeddedos-org/eSyncBridge-Agents"
COPY = ["action.yml", "run.py", "README.md", "CHANGELOG.md", "examples", "workflow-templates"]
LICENSES = ["LICENSE-APACHE", "LICENSE-MIT"]
_SKIP = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}


class DistError(RuntimeError):
    pass


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()  # noqa: S603,S607


def _copytree(src: str, dst: str) -> None:
    for dirpath, dirnames, filenames in os.walk(src, followlinks=True):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP)
        rel = os.path.relpath(dirpath, src)
        os.makedirs(os.path.join(dst, rel), exist_ok=True)
        for name in sorted(filenames):
            if name.endswith((".pyc", ".pyo")):
                continue
            shutil.copyfile(os.path.join(dirpath, name), os.path.join(dst, rel, name))  # dereferences symlinks


def _files(root: str) -> list[str]:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            out.append(os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/"))
    return sorted(out)


def verify(out: str) -> None:
    """Marketplace and safety checks on a built tree. Raises DistError listing every problem."""
    problems = []
    roots = [n for n in os.listdir(out) if n in ("action.yml", "action.yaml")]
    if roots != ["action.yml"]:
        problems.append(f"expected exactly one action.yml at the root, found {roots}")
    if os.path.isdir(os.path.join(out, ".github", "workflows")):
        problems.append("the distribution must not contain .github/workflows")
    for dirpath, dirnames, filenames in os.walk(out):
        for name in dirnames + filenames:
            path = os.path.join(dirpath, name)
            if os.path.islink(path):
                problems.append(f"symlink in distribution: {os.path.relpath(path, out)}")
            if name in ("action.yml", "action.yaml") and dirpath != out:
                problems.append(f"extra action metadata: {os.path.relpath(path, out)}")
            if name.endswith((".pyc", ".env")) or name == "__pycache__":
                problems.append(f"build artefact in distribution: {os.path.relpath(path, out)}")
    if not os.path.isfile(os.path.join(out, "esyncbridge_core", "cli.py")):
        problems.append("esyncbridge_core was not copied")
    if problems:
        raise DistError("; ".join(problems))


def build(out: str, commit: str | None = None) -> dict:
    out = os.path.realpath(out)
    root = os.path.realpath(ROOT)
    if os.path.commonpath([out, root]) == out:  # the repository itself or one of its parents (/, $HOME, ..)
        raise DistError(f"refusing to replace {out}: it contains the source tree")
    if os.path.commonpath([out, root]) == root and not out.startswith(os.path.join(root, "dist") + os.sep):
        raise DistError(f"refusing to write inside the source tree outside dist/: {out}")
    if os.path.exists(out):
        # Only ever delete a previous build (or an empty directory), never an arbitrary directory passed as --out.
        if os.listdir(out) and not os.path.isfile(os.path.join(out, "PROVENANCE.json")):
            raise DistError(f"refusing to replace {out}: it is not empty and is not a previous build "
                            "(no PROVENANCE.json)")
        shutil.rmtree(out)
    os.makedirs(out)
    for name in COPY:
        src = os.path.join(PKG, name)
        if os.path.isdir(src):
            _copytree(src, os.path.join(out, name))
        else:
            shutil.copyfile(src, os.path.join(out, name))
    _copytree(os.path.join(ROOT, "esyncbridge_core"), os.path.join(out, "esyncbridge_core"))
    for name in LICENSES:
        shutil.copyfile(os.path.join(ROOT, name), os.path.join(out, name))

    if commit is None:
        commit = _git("rev-parse", "HEAD")
        dirty = bool(_git("status", "--porcelain", "--", "packages/github_action", "esyncbridge_core", *LICENSES))
    else:
        dirty = False
    sys.path.insert(0, ROOT)
    from esyncbridge_core import __version__

    files = {}
    for rel in _files(out):
        with open(os.path.join(out, rel), "rb") as f:
            files[rel] = hashlib.sha256(f.read()).hexdigest()
    provenance = {"source_repository": SOURCE_REPO, "source_commit": commit, "source_dirty": dirty,
                  "version": __version__, "files": files}
    with open(os.path.join(out, "PROVENANCE.json"), "w", encoding="utf-8") as f:
        json.dump(provenance, f, indent=2, sort_keys=True)
        f.write("\n")
    verify(out)
    return provenance


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    p.add_argument("--out", default=os.path.join(ROOT, "dist", "github-action"))
    p.add_argument("--commit", help="source commit to record (default: git HEAD)")
    a = p.parse_args(argv)
    try:
        prov = build(a.out, a.commit)
    except DistError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    note = " (WARNING: uncommitted changes in the source)" if prov["source_dirty"] else ""
    print(f"built {a.out}: version {prov['version']}, {len(prov['files'])} files, source {prov['source_commit']}{note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
