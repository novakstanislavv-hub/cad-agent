"""Local JSON job runner: explicitly approved, read-only DXF inspection."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import tempfile

from cad_agent import REPO, VERSION as CAD_VERSION, inventory, sha256
from dxf_analyzer import analyze

VERSION = "0.3.0"
MAX_JOB_BYTES = 16384
FIELDS = {"schema_version", "operation", "input"}
UNIT_FIELDS = {"meters_per_unit", "unit_evidence"}
EXTENDED = "analyze_dxf_extended"


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def parse_job(raw):
    if len(raw) > MAX_JOB_BYTES:
        raise ValueError("Job exceeds 16 KiB.")
    job = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_keys)
    if type(job) is not dict or not FIELDS <= set(job):
        raise ValueError("Expected schema_version, operation, input.")
    allowed = (FIELDS, FIELDS | UNIT_FIELDS) if job["operation"] == EXTENDED else (FIELDS,)
    if set(job) not in allowed:
        raise ValueError("Unexpected or incomplete job fields.")
    if type(job["schema_version"]) is not int or job["schema_version"] != 1:
        raise ValueError("Unsupported schema version.")
    if job["operation"] not in ("inspect_dxf", "analyze_dxf", EXTENDED):
        raise ValueError("Operation not allowed.")
    if UNIT_FIELDS <= set(job):
        factor, evidence = job["meters_per_unit"], job["unit_evidence"]
        try:
            valid_factor = type(factor) in (int, float) and math.isfinite(factor) and factor > 0
        except OverflowError:
            valid_factor = False
        if not valid_factor or type(evidence) is not str or not evidence.strip() or len(evidence) > 500 or not evidence.isprintable():
            raise ValueError("Invalid unit confirmation.")
    name = job["input"]
    if type(name) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\.dxf", name, re.I):
        raise ValueError("Input must be a simple DXF filename, not a path.")
    reserved = {"CON", "PRN", "AUX", "NUL"} | {f"{p}{i}" for p in ("COM", "LPT") for i in range(10)}
    if name.split(".")[0].upper() in reserved or ".." in name:
        raise ValueError("Reserved or unsafe filename.")
    return job


def resolve_source(folder, name):
    candidate = folder / name
    source = candidate.resolve(strict=True)
    if source != candidate or source.is_relative_to(REPO) or not source.is_file():
        raise ValueError("Input must be a regular DXF in the job directory, not a link.")
    return source


def import_job(text, folder):
    """Validate explicitly supplied clipboard text, then create a new local job."""
    raw = text.encode("utf-8")
    job = parse_job(raw)
    folder = Path(folder).resolve(strict=True)
    if folder.is_relative_to(REPO) or not folder.is_dir():
        raise ValueError("Select a local folder outside the repository.")
    resolve_source(folder, job["input"])
    output = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", prefix="job-import-",
                                         suffix=".json", dir=folder, delete=False) as stream:
            output = Path(stream.name)
            stream.write(raw)
            return output
    except Exception:
        if output is not None:
            output.unlink(missing_ok=True)
        raise


def read_job_details(path):
    path = path.resolve(strict=True)
    if path.is_relative_to(REPO) or path.suffix.lower() != ".json" or not path.is_file():
        raise ValueError("Select a local JSON job file outside the repository.")
    with path.open("rb") as stream:
        raw = stream.read(MAX_JOB_BYTES + 1)
    job = parse_job(raw)
    source = resolve_source(path.parent, job["input"])
    return path, source, hashlib.sha256(raw).hexdigest(), job


def read_job(path):
    job, source, job_hash, details = read_job_details(path)
    return job, source, job_hash, details["operation"]


def execute(job_path, expected_job_sha256=None):
    job, source, job_hash, details = read_job_details(job_path)
    if expected_job_sha256 is not None and job_hash != expected_job_sha256:
        raise RuntimeError("Job changed since preview; select it again.")
    operation = details["operation"]
    before = sha256(source)
    if operation == EXTENDED:
        from dxf_analyzer_v030 import analyze as extended_analyze
        data = extended_analyze(source, details.get("meters_per_unit"), details.get("unit_evidence"))
    elif operation == "analyze_dxf":
        data = analyze(source)
    else:
        data = inventory(source)
    if operation != "inspect_dxf" and (data["source_sha256"] != before or not data["source_unchanged"]):
        raise RuntimeError("Analyzer source verification failed.")
    if sha256(source) != before or sha256(job) != job_hash:
        raise RuntimeError("An input changed during inspection.")
    report = {
        "runner_version": VERSION,
        "cad_agent_version": CAD_VERSION,
        "schema_version": 1,
        "operation": operation,
        "input": source.name,
        "source_sha256": before,
        "job_sha256": job_hash,
        "source_unchanged": True,
        "job_unchanged": True,
        "inventory": data,
        "passed": True,
    }
    payload = json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False)
    folder = Path(tempfile.mkdtemp(prefix="cad-agent-result-", dir=job.parent))
    output = folder / "result.json"
    with output.open("x", encoding="utf-8") as stream:
        stream.write(payload + "\n")
    return output, report


def format_summary(report):
    lines = [f"OPERATION: {report['operation']}", f"OBJECTS: {report['inventory']['objects']}"]
    if report["operation"] == EXTENDED:
        summary = report["inventory"]["summary"]
        for key in ("analyzer_version", "expanded_objects", "measured_objects", "curved_polylines_measured",
                    "block_definitions", "block_instances", "used_layers", "defined_layers", "text_records",
                    "attribute_records", "units_status", "limit_hit", "types", "exclusions_by_reason"):
            value = summary[key]
            if isinstance(value, dict):
                value = json.dumps(value, ensure_ascii=True, sort_keys=True)
            lines.append(f"{key.upper()}: {value}")
    lines += [f"SOURCE UNCHANGED: {report['source_unchanged']}", f"JOB UNCHANGED: {report['job_unchanged']}",
              f"JOB {'PASSED' if report['passed'] else 'FAILED'}"]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("job", type=Path, help="Explicitly selected local JSON job")
    args = parser.parse_args()
    try:
        output, report = execute(args.job)
        print(format_summary(report))
        print("RESULT:", output)
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
