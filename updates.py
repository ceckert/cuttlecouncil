"""Explicit source updates for the paired macOS app and local runtime."""

import ast
import fcntl
import os
from pathlib import Path
import plistlib
import re
import shutil
import sys
import tempfile

import publish
import review as r

VERSION = "0.3.1"
REPO = "ceckert/cuttlecouncil"
APP = "CuttleCouncil.app"
RUNTIME = (
    "audits.py",
    "autogrades.py",
    "families.py",
    "comparison.py",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "review.py",
    "followup.py",
    "supervisor.py",
    "publish.py",
    "evaluation.py",
    "forecasts.py",
    "routing.py",
    "planner.py",
    "replanning.py",
    "context_index.py",
    "late_coverage.py",
    "services.py",
    "workstation.py",
    "system_one.py",
    "dashboard.py",
    "history_index.py",
    "judgments.py",
    "outcomes.py",
    "updates.py",
)


def version(value):
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}", value):
        raise r.Failure("expected a stable release")
    return tuple(map(int, value.split(".")))


def latest():
    base = "repos/" + REPO
    release = publish.api(base + "/releases/latest")
    tag = release["tag_name"]
    if release["draft"] or release["prerelease"] or not tag.startswith("v"):
        raise r.Failure("expected a published stable tag")
    available = version(tag[1:]) > version(VERSION)
    ref = publish.api(base + "/git/ref/tags/" + tag)["object"]
    sha = ref["sha"]
    if ref["type"] != "commit" or not re.fullmatch("[a-f0-9]{40}", sha):
        raise r.Failure("expected a direct release commit")
    commit = publish.api(base + "/commits/" + sha)
    comparison = publish.api(base + "/compare/" + sha + "...main?per_page=1")
    if (
        commit["sha"] != sha
        or commit["commit"]["verification"]["verified"] is not True
        or comparison["merge_base_commit"]["sha"] != sha
    ):
        raise r.Failure("expected a verified release commit on main")
    return dict(tag=tag, sha=sha, available=available, installed=VERSION)


def run(args, source, timeout=180):
    env = dict(
        r.environment(),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
    )
    return r.run(args, cwd=source, env=env, timeout=timeout)[0].decode().strip()


def check_app(app, expected):
    if app.is_symlink():
        raise r.Failure("expected a local app bundle")
    run(["/usr/bin/codesign", "--verify", "--strict", str(app)], app.parent)
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if (
        info["CFBundleIdentifier"] != "io.github.ceckert.cuttlecouncil"
        or info["CFBundleShortVersionString"] != expected
    ):
        raise r.Failure("unexpected app or version")


def build(source, tag, sha):
    # Never execute a checkout until its commit matches the confirmed release.
    run(["git", "init", "-q"], source)
    run(
        [
            "git",
            "fetch",
            "--no-tags",
            "--depth=1",
            f"https://github.com/{REPO}.git",
            "refs/tags/" + tag,
        ],
        source,
    )
    if run(["git", "rev-parse", "FETCH_HEAD^{commit}"], source) != sha:
        raise r.Failure("release tag moved")
    run(["git", "checkout", "--detach", sha], source)
    run([sys.executable, "-IB", "-m", "unittest", "discover"], source, 600)
    run(["/bin/sh", "macos/build.sh"], source, 600)
    check_app(source / "build" / APP, tag[1:])


def target_runtime(source):
    """Read the new release's literal manifest without importing its updater."""
    path = source / "updates.py"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 256_000:
        raise r.Failure("invalid release manifest")
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise r.Failure("invalid release manifest") from exc
    assignments = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "RUNTIME"
    ]
    # Reject top-level aliases and mutations, including += and .append(...).
    references = [
        node
        for statement in tree.body
        if not isinstance(
            statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        )
        for node in ast.walk(statement)
        if isinstance(node, ast.Name) and node.id == "RUNTIME"
    ]
    if len(assignments) != 1 or len(references) != 1:
        raise r.Failure("expected one runtime manifest")
    value = assignments[0].value
    if not isinstance(value, (ast.Tuple, ast.List)) or len(value.elts) > 128:
        raise r.Failure("expected a bounded literal runtime manifest")
    names = []
    for entry in value.elts:
        if not isinstance(entry, ast.Constant) or not isinstance(entry.value, str):
            raise r.Failure("expected literal runtime filenames")
        name = entry.value
        if name not in RUNTIME and not re.fullmatch(r"[a-z][a-z_0-9]{0,63}\.py", name):
            raise r.Failure("unsafe runtime filename")
        if (
            name in names
            or (source / name).is_symlink()
            or not (source / name).is_file()
        ):
            raise r.Failure("expected distinct regular runtime files")
        names.append(name)
    # Module removals require a migration, never guess which local files to delete.
    if not set(RUNTIME).issubset(names):
        raise r.Failure("manual upgrade required for runtime removals")
    return tuple(names)


def activate(root, target, source, tag):
    """Keep backups under the runtime. Settings, launcher and job files stay put."""
    check_app(target, VERSION)
    if root.stat().st_dev != target.stat().st_dev:
        raise r.Failure("manual upgrade required across volumes")
    names = target_runtime(source)
    for name in names:
        current = root / name
        if current.is_symlink() or (name in RUNTIME and not current.is_file()):
            raise r.Failure("unexpected installed runtime file")
        if name not in RUNTIME and current.exists():
            raise r.Failure("new runtime file would overwrite a local file")
    backups = root / "backups"
    if backups.is_symlink():
        raise r.Failure("unexpected backup symlink")
    backups.mkdir(mode=0o700, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix="before-" + tag + "-", dir=backups))
    for name in RUNTIME:
        shutil.copy2(root / name, backup / name)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)
        for name in names:
            shutil.copy2(source / name, stage / name)
        shutil.copytree(source / "build" / APP, stage / APP)
        check_app(stage / APP, tag[1:])
        installed_files = []
        target.rename(backup / APP)
        try:
            for name in names:
                (stage / name).replace(root / name)
                installed_files.append(name)
            (stage / APP).rename(target)
            check_app(target, tag[1:])
            run([sys.executable, "-IB", str(root / "supervisor.py"), "snapshot"], root)
            installed = run(
                [sys.executable, "-IB", str(root / "supervisor.py"), "version"], root
            )
            if installed != tag[1:]:
                raise r.Failure("runtime and app versions differ")
        except BaseException:
            if target.exists():
                target.rename(stage / APP)
            (backup / APP).rename(target)
            for name in reversed(installed_files):
                if name in RUNTIME:
                    (backup / name).replace(root / name)
                else:
                    (root / name).unlink(missing_ok=True)
            raise
    return backup


def install(root, tag, sha):
    if sys.platform != "darwin" or Path(__file__).resolve().parent != root.resolve():
        raise r.Failure("install from the registered macOS runtime")
    target = Path.home() / "Applications" / APP
    with (root / "update.lock").open("a") as update_lock:
        fcntl.flock(update_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        release = latest()
        if not release["available"] or (tag, sha) != (release["tag"], release["sha"]):
            raise r.Failure("release changed or already installed")
        check_app(target, VERSION)
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            build(source, tag, sha)
            if latest() != release:
                raise r.Failure("release changed while building")
            with (root / "supervisor.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                return activate(root, target, source, tag)
