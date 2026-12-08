#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
python3 examples/demo/run_audit_demo.py > examples/demo/audit_report.json
python3 -m artifactaudit.litbatch --selftest
