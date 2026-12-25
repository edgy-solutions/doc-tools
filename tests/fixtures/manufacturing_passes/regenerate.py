"""Write ``<case>.expected.json`` from the plugin AS IT IS NOW.

Run from the repository root, under the shared test lock:
    flock -w 14400 -E 75 ~/.test-lock/linux.lock .venv/bin/python tests/fixtures/manufacturing_passes/regenerate.py

Each file records the commit of the plugin code it came from. The expected
files were generated from the OLD plugin (the one that calls the model itself)
and are not regenerated when the plugin moves: that is the proof.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent


def load_cases():
    spec = importlib.util.spec_from_file_location("mfg_cases", HERE / "cases.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["mfg_cases"] = mod
    spec.loader.exec_module(mod)
    return mod


def main():
    cases = load_cases()
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    for case in cases.CASES:
        data = {"generated_from_commit": sha, "case": case.name,
                "describe": case.describe, **cases.run_case(case)}
        (HERE / f"{case.name}.expected.json").write_text(
            json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        print(case.name, "ok")


if __name__ == "__main__":
    main()
