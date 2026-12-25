"""Assemble the exact stdin shared by the source and image checks."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def runtime_script():
    shell = (HERE / "check-runtime.sh").read_text()
    analyzer = (HERE / "mgr_modules.py").read_text()
    if "MGR" in analyzer.splitlines() or shell.count("raise SystemExit('MGR analyzer was not supplied')") != 1:
        raise ValueError("Invalid MGR analyzer delimiter")
    return shell.replace("raise SystemExit('MGR analyzer was not supplied')", analyzer)
