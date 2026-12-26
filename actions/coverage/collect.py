"""Push CI only. Collect a small report from a disposable test checkout."""

from collections import defaultdict
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import tempfile
import zlib

HERE = Path(__file__).resolve().parent
SAFE = re.compile(r"[a-zA-Z0-9_@.][a-zA-Z0-9_@./+\[\]-]{0,500}")
LIMIT = 32_000_000


def nearest(path, tracked, marker):
    return next(
        (str(d) for d in Path(path).parents if str(d / marker) in tracked), None
    )


def parse_lines(data, workspace, selected):
    """Also used for normalized Go statement records. Never open report paths."""
    result = {}
    path = None
    for line in data.splitlines():
        if line.startswith("SF:"):
            if path is not None:
                raise ValueError("unterminated record")
            path = str(Path(workspace) / line[3:])
            hits = {}
        elif line.startswith("DA:"):
            match = re.fullmatch(r"DA:([1-9][0-9]{0,8}),([0-9]{1,18})", line)
            if not match or path is None or int(match[1]) in hits:
                raise ValueError("ambiguous line")
            hits[int(match[1])] = int(match[2]) > 0
        elif line == "end_of_record":
            if path is None or path in result:
                raise ValueError("ambiguous file")
            if path in selected and hits:
                result[path] = hits
            path = None
    if path is not None:
        raise ValueError("truncated report")
    return result


def encode(reports):
    rows = []
    for path, hits in sorted(reports.items()):
        if not hits:
            continue
        if not SAFE.fullmatch(path) or ".." in Path(path).parts:
            raise ValueError("invalid path")
        rows.append("SF:" + path)
        rows.extend(f"DA:{n},{int(h)}" for n, h in sorted(hits.items()))
        rows.append("end_of_record")
    data = "".join(row + "\n" for row in rows).encode()
    if len(data) > 2_000_000 or len(zlib.compress(data)) > 510_000:
        raise ValueError("report exceeds ingestion limits")
    return data


def git(*args):
    return sp.check_output(["git", *args]).decode()


def select():
    if git("rev-parse", "HEAD").strip() != os.environ["GITHUB_SHA"]:
        raise ValueError("wrong checkout")
    tracked = {
        row.split("\t", 1)[1]
        for row in git("ls-files", "--stage", "-z").split("\0")
        if row.startswith(("100644 ", "100755 "))
    }
    diff = git("diff", "--no-renames", "--name-only", "-z", "origin/main...HEAD")
    changed = set(diff.split("\0")) & tracked
    # An edit to the collector workflow exercises a real, small package even
    # if the change has no executable lines. No coverage is inferred for YAML.
    if ".github/workflows/council-coverage.yml" in changed:
        smoke = os.environ["SMOKE_FILE"]
        if smoke not in tracked or not smoke.endswith(".go"):
            raise ValueError("missing smoke source")
        changed.add(smoke)
    modules, workspaces = defaultdict(list), defaultdict(list)
    for name in sorted(changed):
        if not SAFE.fullmatch(name):
            continue
        if name.endswith(".go") and not name.endswith("_test.go"):
            module = nearest(name, tracked, "go.mod")
            if module and not set(Path(name).parts) & {"vendor", "testdata"}:
                modules[module].append(name)
        elif name.endswith((".ts", ".tsx")) and not re.search(
            r"(__tests__/|\.(spec|test|d)\.tsx?$)", name
        ):
            pkg = nearest(name, tracked, "package.json")
            if pkg and pkg in os.environ["VITEST_WORKSPACES"].split():
                workspaces[pkg].append(name)
    return modules, workspaces


def tool_dirs(workspaces, which=shutil.which):
    required = ("go", "node") if workspaces else ("go",)
    optional = () if workspaces else ("node",)
    dirs = []
    for name in required:
        found = which(name)
        if not found:
            raise FileNotFoundError(f"required tool not found on PATH: {name}")
        parent = str(Path(found).parent)
        if parent not in dirs:
            dirs.append(parent)
    for name in optional:
        found = which(name)
        if found:
            parent = str(Path(found).parent)
            if parent not in dirs:
                dirs.append(parent)
    return dirs


def collect(tmp, modules, workspaces):
    # Use a different uid from the runner. The reporting code and original
    # sources stay runner-owned. No Actions env, caches or git credentials.
    home = tmp / "home"
    home.mkdir()
    repo = home / "repo"
    shutil.copytree(
        ".", repo, symlinks=True, ignore=shutil.ignore_patterns(".git", "node_modules")
    )
    tmp.chmod(0o711)
    sp.run(["sudo", "-n", "chown", "-Rh", "nobody", home], check=True)
    path = tool_dirs(workspaces)
    env = [
        "sudo",
        "-n",
        "-u",
        "nobody",
        "/usr/bin/env",
        "-i",
        "CI=true",
        f"HOME={home}",
        "PATH=" + ":".join([str(home / "bin"), *path, "/usr/bin", "/bin"]),
        "GOTOOLCHAIN=local",
        "GOWORK=off",
    ]

    def run(*args, cwd=repo):
        # Do not relay test output as Actions workflow commands.
        with tempfile.TemporaryFile() as log:
            # The disposable checkout may be 0700 after copying. Change
            # directory only after dropping privileges.
            result = sp.run(
                [*env, "/usr/bin/env", f"--chdir={cwd}", *args],
                cwd=tmp,
                stdout=log,
                stderr=log,
            )
            if result.returncode:
                log.seek(max(0, log.tell() - 2000))
                print("Test command failed", ascii(log.read()).replace("::", ": :"))
                result.check_returncode()

    def read(name):
        # Read as the test user too. Neither symlinks nor oversized intermediate
        # reports can make the collector read privileged files into the artifact.
        data = sp.check_output(
            [*env, "/usr/bin/head", "-c", str(LIMIT + 1), name], cwd=tmp, timeout=10
        )
        if len(data) > LIMIT:
            raise ValueError("oversize intermediate report")
        return data

    reports = {}
    if modules:
        tool = tmp / "project-lines"
        sp.run(
            ["go", "build", "-o", tool, HERE / "lines.go"],
            cwd=HERE,
            check=True,
            env=dict(os.environ, GOWORK="off", GO111MODULE="off"),
        )
    for i, (module, files) in enumerate(modules.items()):
        mod = (Path(module) / "go.mod").read_text()
        prefix = re.search(r"(?m)^module\s+(\S+)", mod)[1]
        rel = [str(Path(f).relative_to(module)) for f in files]
        packages = sorted({"./" + str(Path(f).parent) for f in rel})
        profile = home / f"profile-{i}"
        run(
            "go",
            "test",
            "-mod=readonly",
            "-covermode=atomic",
            f"-coverprofile={profile}",
            *packages,
            cwd=repo / module,
        )
        clean = tmp / "profile"
        clean.write_bytes(read(profile))
        data = sp.check_output([tool, clean, prefix, *rel], cwd=module, timeout=30)
        reports.update(parse_lines(data.decode(), module, files))
    if workspaces:
        run(
            "npm",
            "install",
            "--global",
            "--prefix",
            home,
            "pnpm@12.23.0",
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
            cwd=home,
        )
        run("node", home / "lib/node_modules/pnpm/install.js", cwd=home)
        run("pnpm", "install", "--frozen-lockfile", "--ignore-scripts")
        run("pnpm", "run", "build:libs")
    for i, (workspace, files) in enumerate(workspaces.items()):
        pkg = repo / workspace
        provider = pkg / "node_modules/@vitest/coverage-v8"
        if not provider.exists():
            run("mkdir", "-p", provider.parent)
            run("ln", "-s", repo / "tests/node_modules/@vitest/coverage-v8", provider)
        output = home / f"cov-{i}"
        run(
            "pnpm",
            "exec",
            "vitest",
            "related",
            "--run",
            "--passWithNoTests",
            "--coverage.enabled",
            "--coverage.reporter=lcovonly",
            f"--coverage.reportsDirectory={output}",
            *[str(repo / name) for name in files],
            cwd=pkg,
        )
        report = output / "lcov.info"
        if sp.run([*env, "/usr/bin/test", "-f", report], cwd=tmp).returncode == 0:
            reports.update(parse_lines(read(report).decode(), workspace, files))
    return reports


def main():
    modules, workspaces = select()
    data = b""
    if modules or workspaces:
        # The disposable tree has two owners. Remove test-owned contents as
        # their owner before the runner removes its own private parent.
        tmp = Path(tempfile.mkdtemp(dir="/tmp"))
        try:
            reports = collect(tmp, modules, workspaces)
            data = encode(reports)
            print(
                f"Measured {sum(map(len, reports.values()))} lines across {len(reports)} sources"
            )
            if ".github/workflows/council-coverage.yml" in git(
                "diff", "--name-only", "-z", "origin/main...HEAD"
            ).split("\0") and not reports.get(os.environ["SMOKE_FILE"]):
                raise ValueError("smoke test reported no lines")
        finally:
            # Python 3.12 TemporaryDirectory may attempt chmod on another
            # user's directories even with ignore_cleanup_errors=True.
            sp.run(
                [
                    "sudo",
                    "-n",
                    "-u",
                    "nobody",
                    "/usr/bin/find",
                    tmp / "home",
                    "-mindepth",
                    "1",
                    "-delete",
                ],
                cwd=tmp,
                check=False,
                stderr=sp.DEVNULL,
            )
            shutil.rmtree(tmp, ignore_errors=True)
    if data:
        path = Path(os.environ["RUNNER_TEMP"]) / "lcov.info"
        with path.open("xb") as stream:
            stream.write(data)
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            print("measured=true", file=f)


if __name__ == "__main__":
    main()
