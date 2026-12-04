"""Local JSON job runner: explicitly approved, read-only DXF inspection."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

from cad_agent import REPO, VERSION as CAD_VERSION, inventory, sha256
from dxf_analyzer import analyze

VERSION = "0.2.0"
MAX_JOB_BYTES = 16384
FIELDS = {"schema_version", "operation", "input"}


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
    if type(job) is not dict or set(job) != FIELDS:
        raise ValueError("Expected exactly schema_version, operation, input.")
    if type(job["schema_version"]) is not int or job["schema_version"] != 1:
        raise ValueError("Unsupported schema version.")
    if job["operation"] not in ("inspect_dxf", "analyze_dxf"):
        raise ValueError("Operation not allowed.")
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


def read_job(path):
    path = path.resolve(strict=True)
    if path.is_relative_to(REPO) or path.suffix.lower() != ".json" or not path.is_file():
        raise ValueError("Select a local JSON job file outside the repository.")
    with path.open("rb") as stream:
        raw = stream.read(MAX_JOB_BYTES + 1)
    job = parse_job(raw)
    source = resolve_source(path.parent, job["input"])
    return path, source, hashlib.sha256(raw).hexdigest(), job["operation"]


def execute(job_path):
    job, source, job_hash, operation = read_job(job_path)
    before = sha256(source)
    if operation == "analyze_dxf":
        data = analyze(source)
        if data["source_sha256"] != before or not data["source_unchanged"]:
            raise RuntimeError("Analyzer source verification failed.")
    else:
        data = inventory(source)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("job", type=Path, help="Explicitly selected local JSON job")
    args = parser.parse_args()
    try:
        output, report = execute(args.job)
        print("OBJECTS:", report["inventory"]["objects"])
        print("SOURCE UNCHANGED:", report["source_unchanged"])
        print("JOB UNCHANGED:", report["job_unchanged"])
        print("RESULT:", output)
        print("JOB PASSED")
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
