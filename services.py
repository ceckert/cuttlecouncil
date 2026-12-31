"""Install one user timer. Setup alone never schedules a review."""

from pathlib import Path
import os
import plistlib
import subprocess
import sys
import tempfile

import review as r

POLL_INTERVAL = 45
LABEL = "local.pr-supervisor"
UNIT = "cuttlecouncil"
LAUNCHER = Path.home() / ".local/bin/cuttlecouncil"


def units(launcher):
    path = (
        str(launcher)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("%", "%%")
        .replace("$", "$$")
    )
    return {
        "service": f"""[Unit]
Description=CuttleCouncil pull request review

[Service]
Type=oneshot
ExecStart="{path}" tick
UMask=0077
""",
        "timer": f"""[Unit]
Description=Poll GitHub for CuttleCouncil

[Timer]
OnStartupSec=20s
OnUnitInactiveSec={POLL_INTERVAL}s
AccuracySec=10s

[Install]
WantedBy=timers.target
""",
    }


def install(root):
    if sys.platform == "darwin":
        plist = dict(
            Label=LABEL,
            ProgramArguments=[str(LAUNCHER), "tick"],
            RunAtLoad=True,
            StartInterval=POLL_INTERVAL,
            StandardOutPath=str(root / "service.log"),
            StandardErrorPath=str(root / "service.err"),
        )
        path = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
        path.parent.mkdir(parents=True, exist_ok=True)
        if (
            path.exists()
            and plistlib.loads(path.read_bytes())["ProgramArguments"]
            != plist["ProgramArguments"]
        ):
            raise r.Failure("LaunchAgent name conflict")
        path.write_bytes(plistlib.dumps(plist))
        domain = f"gui/{os.getuid()}"
        if subprocess.run(
            ["launchctl", "print", f"{domain}/{LABEL}"], capture_output=True
        ).returncode:
            subprocess.run(["launchctl", "bootstrap", domain, str(path)], check=True)
    elif sys.platform.startswith("linux"):
        install_linux()
    else:
        raise r.Failure("schedule 'cuttlecouncil tick' with a user timer on this OS")


def write_unit(path, data):
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(data)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def install_linux():
    command = ["systemctl", "--user"]
    timer = UNIT + ".timer"
    try:
        subprocess.run(
            [*command, "show", "--property=Version"],
            capture_output=True,
            check=True,
            timeout=10,
        )
        enabled, active = (
            subprocess.run(
                [*command, status, "--quiet", timer], capture_output=True, timeout=10
            ).returncode
            == 0
            for status in ("is-enabled", "is-active")
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise r.Failure(
            "systemd user manager unavailable. Check systemctl --user status "
            "or schedule 'cuttlecouncil tick' yourself."
        ) from error

    directory = Path.home() / ".config/systemd/user"
    files = {
        directory / f"{UNIT}.{ext}": text.encode()
        for ext, text in units(LAUNCHER).items()
    }
    original = {}
    for path in files:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise r.Failure("systemd unit name conflict")
        original[path] = path.read_bytes() if path.exists() else None
        if original[path] is not None and b"CuttleCouncil" not in original[path]:
            raise r.Failure("systemd unit name conflict")

    directory.mkdir(parents=True, exist_ok=True)
    written = []
    activating = False
    try:
        for path, content in files.items():
            write_unit(path, content)
            written.append(path)
        subprocess.run([*command, "daemon-reload"], check=True)
        activating = True
        subprocess.run([*command, "enable", "--now", timer], check=True)
    except (OSError, subprocess.SubprocessError) as error:
        # Undo only transitions requested here. An existing timer may be running.
        rollback = []
        if activating:
            if not active:
                rollback.append(["stop", timer])
            if not enabled:
                rollback.append(["disable", timer])
        failed = False
        for args in rollback:
            try:
                subprocess.run(command + args, check=True)
            except (OSError, subprocess.SubprocessError):
                failed = True
        for path in written:
            try:
                if original[path] is None:
                    path.unlink(missing_ok=True)
                else:
                    write_unit(path, original[path])
            except OSError:
                failed = True
        try:
            subprocess.run([*command, "daemon-reload"], check=True)
        except (OSError, subprocess.SubprocessError):
            failed = True
        detail = " Verify unit files and timer state before retrying." if failed else ""
        raise r.Failure("systemd user timer installation failed." + detail) from error
