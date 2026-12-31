"""Validate the Ossie model with the official Apache Ossie validator.

The validator is a script in the apache/ossie repository, not part of a
package, so this downloads it (and the JSON schema) once, from the same pinned
commit as the `apache-ossie` SDK in requirements-pipeline.txt, into `.ossie/`
(git-ignored). Then it runs it on semantic/ga_analytics.ossie.yaml.

The Airflow image downloads both files when it is built (--download-only), so
the publish DAG does not need GitHub.

Run:
    python -m semantic.validate_ossie                        # macOS / Linux / CI
    .\\.venv\\Scripts\\python.exe -m semantic.validate_ossie   # Windows PowerShell
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import urllib.request

from ingestion.settings import ROOT

# Keep in step with the apache-ossie pin in requirements-pipeline.txt (ADR-009).
OSSIE_COMMIT = "0d83b6dcdb5e958756524e91cdc99176821d365f"
RAW = f"https://raw.githubusercontent.com/apache/ossie/{OSSIE_COMMIT}"
CACHE = ROOT / ".ossie" / OSSIE_COMMIT[:7]
MODEL = ROOT / "semantic" / "ga_analytics.ossie.yaml"


def fetch(path: str) -> str:
    target = CACHE / path
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(f"{RAW}/{path}", timeout=30) as response:  # noqa: S310 (fixed https URL)
            target.write_bytes(response.read())
    return str(target)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate the Ossie model.")
    parser.add_argument("--download-only", action="store_true", help="only download the validator")
    args = parser.parse_args(argv)

    validator = fetch("validation/validate.py")
    schema = fetch("core-spec/ossie-schema.json")
    if args.download_only:
        return 0
    return subprocess.call([sys.executable, validator, "--schema", schema, str(MODEL)])  # noqa: S603


if __name__ == "__main__":
    sys.exit(main())
