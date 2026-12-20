#!/usr/bin/env bash
# Run every check before you open or update a pull request (CI runs the same checks).
#
#   scripts/check.sh
#
# 1. ruff + pytest with each local Python of 3.10 and 3.12 (else the default python3)
# 2. shellcheck on the shell scripts (local binary, else the koalaman/shellcheck image)
# 3. install smoke test (tests/install_smoke.sh) in debian:12 and ubuntu:24.04 containers
#
# Exits non-zero if any step fails. Without Docker the smoke test cannot run; that is
# reported loudly and counts as a failure. Paste the full output into your PR.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "${ROOT}" || exit 1
RESULTS=()
FAILED=0

record() {  # record <name> <exit code>
  if [[ "$2" -eq 0 ]]; then RESULTS+=("PASS  $1"); else RESULTS+=("FAIL  $1"); FAILED=1; fi
}
banner() { printf '\n======== %s ========\n' "$*"; }

# ---------------------------------------------------------------- 1. python
PYTHONS=()
for v in 3.10 3.12; do
  command -v "python${v}" >/dev/null 2>&1 && PYTHONS+=("python${v}")
done
if [[ ${#PYTHONS[@]} -eq 0 ]]; then
  PYTHONS=(python3)
  echo "Neither python3.10 nor python3.12 found; using python3 ($(python3 --version 2>&1))."
fi

for py in "${PYTHONS[@]}"; do
  ver="$("${py}" -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
  banner "Python ${ver}: ruff + pytest"
  venv="${ROOT}/.check/venv-${ver}"
  if [[ ! -x "${venv}/bin/python" ]]; then
    "${py}" -m venv "${venv}" || { record "python ${ver}: create venv" 1; continue; }
  fi
  if ! "${venv}/bin/pip" install -q --disable-pip-version-check -e ".[dev]"; then
    record "python ${ver}: install" 1
    continue
  fi
  "${venv}/bin/ruff" check .
  record "python ${ver}: ruff check" $?
  "${venv}/bin/python" -m pytest -q
  record "python ${ver}: pytest" $?
done

# ---------------------------------------------------------------- 2. shellcheck
banner "shellcheck"
SCRIPTS=(deploy/install.sh deploy/update.sh deploy/mcp-docker-caddy.sh tests/install_smoke.sh scripts/check.sh)
if command -v shellcheck >/dev/null 2>&1; then
  shellcheck "${SCRIPTS[@]}"
  record "shellcheck ($(shellcheck --version | sed -n 's/^version: //p'))" $?
elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  docker run --rm -v "${ROOT}:/mnt:ro" -w /mnt koalaman/shellcheck:stable "${SCRIPTS[@]}"
  record "shellcheck (docker koalaman/shellcheck:stable)" $?
else
  echo "shellcheck not installed and Docker not available."
  record "shellcheck (NOT RUN)" 1
fi

# ---------------------------------------------------------------- 3. install smoke test
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  for image in debian:12 ubuntu:24.04; do
    banner "install smoke test: ${image}"
    bash tests/install_smoke.sh "${image}"
    record "install smoke test: ${image}" $?
  done
else
  banner "install smoke test"
  echo "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
  echo "!!  SMOKE TEST NOT RUN (冒烟测试未运行): Docker is not available. !!"
  echo "!!  This does not count as passing.                             !!"
  echo "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
  record "install smoke test (NOT RUN: no Docker)" 1
fi

# ---------------------------------------------------------------- summary
banner "summary"
printf '%s\n' "${RESULTS[@]}"
if [[ ${FAILED} -eq 0 ]]; then
  echo "ALL CHECKS PASSED"
else
  echo "SOME CHECKS FAILED"
fi
exit "${FAILED}"
