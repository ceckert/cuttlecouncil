"""Install one user timer. Setup alone never schedules a review."""

from pathlib import Path
import os
import plistlib
import subprocess
import sys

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
        directory = Path.home() / ".config/systemd/user"
        directory.mkdir(parents=True, exist_ok=True)
        for ext, text in units(LAUNCHER).items():
            path = directory / f"{UNIT}.{ext}"
            if path.exists() and "CuttleCouncil" not in path.read_text():
                raise r.Failure("systemd unit name conflict")
            path.write_text(text)
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(
            ["systemctl", "--user", "enable", "--now", UNIT + ".timer"], check=True
        )
    else:
        raise r.Failure("schedule 'cuttlecouncil tick' with a user timer on this OS")
