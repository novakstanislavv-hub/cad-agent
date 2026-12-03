"""CAD Agent 0.1: local synthetic conversion test and DXF inventory."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import ezdxf

VERSION = "0.1.0"
REPO = Path(__file__).resolve().parent


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def script_path(path):
    value = str(path.resolve())
    if not value.isascii() or any(c in value for c in '\r\n"'):
        raise ValueError("SCR paths must be ASCII and contain no quotes or newlines.")
    return '"' + value + '"'


def write_script(path, lines):
    if any(not line or "\r" in line or "\n" in line for line in lines):
        raise ValueError("Each SCR command/argument must occupy one nonempty line.")
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))


def run_core(exe, drawing, script, log):
    with log.open("xb") as stream:
        result = subprocess.run(
            [str(exe), "/i", str(drawing), "/s", str(script)],
            cwd=script.parent, stdin=subprocess.DEVNULL, stdout=stream,
            stderr=subprocess.STDOUT, timeout=120, check=False,
        )
    if result.returncode != 0:
        raise RuntimeError(f"Core Console exit {result.returncode}; see {log}")


def inventory(path):
    doc = ezdxf.readfile(path)
    model = doc.modelspace()
    return {
        "version": doc.dxfversion, "units": doc.units, "objects": len(model),
        "types": dict(Counter(e.dxftype() for e in model)),
        "layers": dict(Counter(e.dxf.layer for e in model)),
        "lines": sorted((e.dxf.layer, tuple(e.dxf.start), tuple(e.dxf.end))
                        for e in model.query("LINE")),
        "circles": sorted((e.dxf.layer, tuple(e.dxf.center), e.dxf.radius)
                          for e in model.query("CIRCLE")),
    }


def make_fixture(path):
    doc = ezdxf.new("R2018")
    doc.units = 6
    doc.layers.new("TEST_NETWORK")
    model = doc.modelspace()
    model.add_line((0, 0), (3, 4), dxfattribs={"layer": "TEST_NETWORK"})
    for center, radius in [((0, 0), 0.5), ((1.5, 2), 0.25), ((3, 4), 1)]:
        model.add_circle(center, radius)
    doc.saveas(path)


def roundtrip(exe, job):
    source = job / "source.dxf"
    make_fixture(source)
    original = sha256(source)
    initial = inventory(source)
    if (initial["version"], initial["units"], initial["objects"]) != ("AC1032", 6, 4):
        raise RuntimeError("Unexpected fixture metadata.")
    working = job / "input.dxf"
    shutil.copyfile(source, working)
    if sha256(working) != original:
        raise RuntimeError("DXF copy verification failed.")
    dwg = job / "converted.dwg"
    save = job / "save.scr"
    write_script(save, ["_.SAVEAS", "2018", script_path(dwg)])
    run_core(exe, working, save, job / "save.log")
    with dwg.open("rb") as stream:
        if stream.read(6) != b"AC1032":
            raise RuntimeError("Unexpected DWG header.")
    dwg_hash = sha256(dwg)
    working_dwg = job / "check_input.dwg"
    shutil.copyfile(dwg, working_dwg)
    if sha256(working_dwg) != dwg_hash:
        raise RuntimeError("DWG copy verification failed.")
    output = job / "check.dxf"
    export = job / "export.scr"
    write_script(export, ["_.DXFOUT", script_path(output), "_Version", "2018", "16"])
    run_core(exe, working_dwg, export, job / "export.log")
    report = {
        "agent_version": VERSION, "roundtrip_match": initial == inventory(output),
        "source_dxf_unchanged": sha256(source) == original,
        "source_dwg_unchanged": sha256(dwg) == dwg_hash,
        "inventory": inventory(output),
    }
    report["passed"] = all(report[key] for key in (
        "roundtrip_match", "source_dxf_unchanged", "source_dwg_unchanged"))
    (job / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-test", action="store_true", help="Run synthetic CAD roundtrip")
    mode.add_argument("--inspect", type=Path, help="Read a local DXF without modifying it")
    args = parser.parse_args()
    try:
        if args.inspect is not None:
            path = args.inspect.resolve(strict=True)
            if path.suffix.lower() != ".dxf" or path.is_relative_to(REPO):
                raise ValueError("Select a DXF outside the public repository.")
            print(json.dumps(inventory(path), indent=2, ensure_ascii=True))
            return 0
        if os.name != "nt":
            raise RuntimeError("Native CAD self-test requires Windows and AutoCAD LT 2022.")
        exe = Path(os.environ["ProgramFiles"]) / "Autodesk" / "AutoCAD LT 2022" / "accoreconsole.exe"
        if not exe.is_file():
            raise FileNotFoundError(exe)
        home = Path.home().resolve()
        if home.is_relative_to(REPO):
            raise RuntimeError("Test workspace must be outside the repository.")
        job = Path(tempfile.mkdtemp(prefix="cad-agent-test-", dir=home))
        print(f"WORKSPACE: {job}", flush=True)
        report = roundtrip(exe, job)
        print(json.dumps(report, indent=2))
        print("SELF-TEST PASSED" if report["passed"] else "SELF-TEST FAILED")
        return 0 if report["passed"] else 1
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
