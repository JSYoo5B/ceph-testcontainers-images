"""Assemble the exact stdin shared by the source and image checks."""
from pathlib import Path

IMAGE = Path(__file__).resolve().parents[1]


def runtime_script():
    shell = (IMAGE / "check-runtime.sh").read_text()
    analyzer = (IMAGE / "mgr_modules.py").read_text()
    if "MGR" in analyzer.splitlines() or shell.count("raise SystemExit('MGR analyzer was not supplied')") != 1:
        raise ValueError("Invalid MGR analyzer delimiter")
    return shell.replace("raise SystemExit('MGR analyzer was not supplied')", analyzer)
