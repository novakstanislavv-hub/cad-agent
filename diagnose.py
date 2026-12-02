"""Read-only environment check for CAD Agent. Python 3.9+; no dependencies."""
import json
import os
import platform
import shutil
import sys
from pathlib import Path


def cad_candidates():
    """Find likely installations in standard locations; not proof of availability."""
    system = platform.system()
    if system == "Windows":
        roots = [Path(os.environ.get(key, fallback)) / "Autodesk"
                 for key, fallback in (("ProgramFiles", r"C:\Program Files"),
                                       ("ProgramFiles(x86)", r"C:\Program Files (x86)"))]
    elif system == "Darwin":
        roots = [Path("/Applications/Autodesk"), Path("/Applications")]
    else:
        roots = []
    found = set()
    for root in roots:
        try:
            for entry in root.glob("AutoCAD*"):
                if not entry.is_dir():
                    continue
                found.add(entry.name)
        except OSError:
            continue
    return sorted(found)


def report():
    return {
        "cad_agent_diagnostic_version": "0.1",
        "os": platform.system(),
        "os_release": platform.release(),
        "architecture": platform.machine(),
        "python": platform.python_version(),
        "git_on_path": shutil.which("git") is not None,
        "autocad_installation_candidates": cad_candidates(),
        "autocad_command_on_path": shutil.which("acad") is not None,
        "core_console_on_path": shutil.which("accoreconsole") is not None,
        "note": "Candidates are hints only. AutoCAD version, edition and automation must be verified separately."
    }


if __name__ == "__main__":
    print(json.dumps(report(), indent=2, ensure_ascii=True))
    sys.exit(0)
