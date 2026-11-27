"""Rebuild and verify a trusted MLflow training run from its local tracking receipt."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path, help="Completed *.tracking.json file")
    parser.add_argument("output", type=Path, help="New directory for the replay")
    args = parser.parse_args()

    root = Path.cwd().resolve()
    verifier = root / "scripts" / "verify_reproduction.py"
    if not verifier.is_file():
        parser.error("Run this from the course repository root with its environment active.")

    receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
    prefix = "sqlite:///"
    uri = receipt.get("tracking_uri", "")
    if receipt.get("status") != "complete" or not uri.startswith(prefix):
        parser.error("Use a completed receipt from a local SQLite tracking store.")
    database = Path(uri.removeprefix(prefix))
    if (
        database.name != "tracking.db"
        or not database.is_absolute()
        or not database.resolve().is_relative_to(root)
        or not database.is_file()
    ):
        parser.error("Open the checkout that originally produced this tracking receipt.")

    output = args.output.resolve()
    if output.exists():
        parser.error(f"Replay directory already exists: {output}")

    from mlflow.artifacts import download_artifacts
    from src.training import verify_run

    output.mkdir(parents=True)
    run_id = receipt["run_id"]
    print(f"Downloading recipe for {run_id}", flush=True)
    recipe = Path(download_artifacts(
        run_id=run_id, artifact_path="recipe", dst_path=str(output), tracking_uri=uri,
    ))
    saved = verify_run(recipe)
    if any(
        actual != receipt[key]
        for key, actual in {
            "config_sha256": saved["config_sha256"],
            "data_sha256": saved["data_sha256"],
            "source_sha256": saved["source"]["source_sha256"],
        }.items()
    ):
        raise SystemExit("Archived recipe does not match the tracking receipt.")

    code = output / "code"
    with ZipFile(recipe / "source.zip") as archive:
        archive.extractall(code)
    subprocess.run(["uv", "sync", "--frozen", "--project", str(code)], check=True)
    executable = code / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    archived_python = [str(executable), "-I"]
    saved_eval = output / "saved-evaluation.json"
    retrained = output / "retrained"
    retrained_eval = output / "retrained-evaluation.json"

    def record(path: Path, command: list[str]) -> None:
        with path.open("w", encoding="utf-8") as stream:
            subprocess.run(command, stdout=stream, check=True)

    record(output / "runtime-paths.txt", [
        *archived_python, "-c", "import sys, src; print(sys.executable); print(src.__file__)",
    ])
    evaluate = [*archived_python, str(code / "scripts" / "evaluate.py"), "--run"]
    record(saved_eval, [*evaluate, str(recipe)])
    subprocess.run([
        *archived_python, str(code / "scripts" / "train.py"),
        "--config", str(recipe / "config.json"), "--output", str(retrained),
    ], check=True)
    record(retrained_eval, [*evaluate, str(retrained)])
    result = subprocess.run([
        sys.executable, str(verifier), "--state", str(database.parent),
        "--run-id", run_id, "--replay", str(output),
    ], stdout=subprocess.DEVNULL)
    report = output / "verification.json"
    if report.is_file():
        status = json.loads(report.read_text(encoding="utf-8"))["status"]
        print(f"Replay {status}: {report}", flush=True)
    raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
