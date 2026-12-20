#!/usr/bin/env bash
# Install smoke test for deploy/install.sh, run in a throwaway Docker container.
#
#   tests/install_smoke.sh debian:12
#   tests/install_smoke.sh ubuntu:24.04
#
# Copies the repo (tracked and new, non-ignored files) to /opt/meta-stats inside
# the container, runs install.sh twice and checks the result. Needs Docker and
# network access to the distribution's package mirror and to PyPI.
# SMOKE_CA_CERT=/path/to/ca.pem adds an extra CA inside the container (for
# networks that inspect TLS).

set -euo pipefail

if [[ "${1:-}" != "--inside" ]]; then
  IMAGE="${1:?usage: tests/install_smoke.sh <docker image>}"
  ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
  WORK="$(mktemp -d)"
  trap 'rm -rf -- "${WORK}"' EXIT
  (cd "${ROOT}" && git ls-files -co --exclude-standard -z | tar --null -T - -cf "${WORK}/repo.tar")
  CA_ARGS=()
  if [[ -n "${SMOKE_CA_CERT:-}" ]]; then
    CA_ARGS=(-v "${SMOKE_CA_CERT}:/smoke-ca.crt:ro")
  fi
  exec docker run --rm "${CA_ARGS[@]}" \
    -v "${WORK}/repo.tar:/repo.tar:ro" \
    -v "${ROOT}/tests/install_smoke.sh:/install_smoke.sh:ro" \
    "${IMAGE}" bash /install_smoke.sh --inside "${IMAGE}"
fi

# ----------------------------------------------------------------- inside the container
IMAGE="${2:-container}"
FAILS=0
pass() { printf '  PASS  %s\n' "$*"; }
fail() { printf '  FAIL  %s\n' "$*"; FAILS=$((FAILS + 1)); }
check() { local name="$1"; shift; if "$@"; then pass "${name}"; else fail "${name}"; fi; }
quiet() { "$@" >/dev/null 2>&1; }
mode_owner() { [[ "$(stat -c '%a %U:%G' "$1")" == "$2" ]] || { echo "        $1 is $(stat -c '%a %U:%G' "$1"), want $2"; return 1; }; }

echo "== ${IMAGE}: preparing"
export DEBIAN_FRONTEND=noninteractive
if [[ -f /smoke-ca.crt ]]; then
  mkdir -p /usr/local/share/ca-certificates
  cp /smoke-ca.crt /usr/local/share/ca-certificates/smoke-ca.crt
  export PIP_CERT=/smoke-ca.crt
fi
apt-get update -qq >/dev/null 2>&1 || true
if ! apt-get install -y -qq python3 ca-certificates >/dev/null 2>&1; then
  echo "  FAIL  preparing: apt could not install python3 (is the package mirror reachable from this container?)"
  echo "== ${IMAGE}: smoke test could not run"
  exit 1
fi
if [[ -f /smoke-ca.crt ]]; then
  update-ca-certificates >/dev/null 2>&1
  export PIP_CERT=/etc/ssl/certs/ca-certificates.crt
fi
mkdir -p /opt/meta-stats
tar -C /opt/meta-stats -xf /repo.tar
echo "   $(python3 --version)"

echo "== ${IMAGE}: install.sh run 1"
set +e
bash /opt/meta-stats/deploy/install.sh > /tmp/run1.log 2>&1
RC1=$?
echo "== ${IMAGE}: install.sh run 2"
bash /opt/meta-stats/deploy/install.sh > /tmp/run2.log 2>&1
RC2=$?
set -e
sed 's/^/   | /' /tmp/run2.log

echo "== ${IMAGE}: checks"
check "first run exits 0" test "${RC1}" -eq 0
check "a. second run exits 0 (idempotent)" test "${RC2}" -eq 0
check "b. metastats is a system user (uid < 1000)" test "$(id -u metastats)" -lt 1000
check "b. metastats shell is nologin" test "$(getent passwd metastats | cut -d: -f7)" = /usr/sbin/nologin
check "c. /opt/meta-stats 755 metastats" mode_owner /opt/meta-stats "755 metastats:metastats"
check "c. /etc/meta-stats 750 metastats" mode_owner /etc/meta-stats "750 metastats:metastats"
check "c. config.env 600 metastats" mode_owner /etc/meta-stats/config.env "600 metastats:metastats"
check "c. /var/lib/meta-stats 750 metastats" mode_owner /var/lib/meta-stats "750 metastats:metastats"
check "c. /var/log/meta-stats 750 metastats" mode_owner /var/log/meta-stats "750 metastats:metastats"
CRON="$(crontab -l -u metastats 2>/dev/null || true)"
check "d. exactly one meta-stats cron block" test "$(grep -c '^# BEGIN meta-stats' <<<"${CRON}")" -eq 1
check "d. cron calls .venv/bin/meta-stats --once" grep -q '/opt/meta-stats/.venv/bin/meta-stats --once' <<<"${CRON}"
check "e. empty config: --check-token skipped" grep -q 'Skipping --check-token' /tmp/run2.log
check "e. empty config: next steps printed" grep -q 'sudoedit /etc/meta-stats/config.env' /tmp/run2.log
check "i. utm_map.csv copied to /etc/meta-stats" test -f /etc/meta-stats/utm_map.csv
check "i. no utm_map.csv in the repo" test ! -e /opt/meta-stats/utm_map.csv
check "meta-stats command works as metastats" quiet runuser -u metastats -- /opt/meta-stats/.venv/bin/meta-stats --help

set +e
bash /opt/meta-stats/deploy/install.sh --with-mcp > /tmp/mcp.log 2>&1
RC3=$?
set -e
check "h. --with-mcp exits 0" test "${RC3}" -eq 0
check "h. mcpstats groups are exactly 'mcpstats metastats'" test "$(id -nG mcpstats)" = "mcpstats metastats"
check "h. service file generated" test -f /etc/systemd/system/meta-stats-mcp.service
check "h. WorkingDirectory is the install directory" grep -qx 'WorkingDirectory=/opt/meta-stats' /etc/systemd/system/meta-stats-mcp.service
check "h. .venv-mcp is root-owned" mode_owner /opt/meta-stats/.venv-mcp "755 root:root"
check "h. MCP config 600 mcpstats" mode_owner /etc/meta-stats-mcp/config.env "600 mcpstats:mcpstats"
check "h. meta-stats-mcp command works as mcpstats" quiet runuser -u mcpstats -- /opt/meta-stats/.venv-mcp/bin/meta-stats-mcp --help
if [[ -d /run/systemd/system ]]; then
  check "h. service enabled" systemctl is-enabled meta-stats-mcp
else
  echo "  SKIP  service enable (no systemd in this container)"
fi

echo "== ${IMAGE}: update.sh"
if apt-get install -y -qq git >/dev/null 2>&1; then
  # A local "origin" owned by metastats (git refuses repos owned by someone else).
  ORIGIN=/srv/meta-stats-origin
  mkdir -p "${ORIGIN}"
  tar -C "${ORIGIN}" -xf /repo.tar
  chown -R metastats:metastats "${ORIGIN}"
  g() { runuser -u metastats -- git -c user.name=smoke -c user.email=smoke@example.invalid "$@"; }
  g -C "${ORIGIN}" init -q -b main
  g -C "${ORIGIN}" add -A
  g -C "${ORIGIN}" commit -qm base
  g -C /opt/meta-stats init -q -b main
  g -C /opt/meta-stats remote add origin "${ORIGIN}"
  g -C /opt/meta-stats fetch -q origin
  g -C /opt/meta-stats reset -q --hard origin/main
  g -C /opt/meta-stats branch -q -u origin/main
  echo smoke > "${ORIGIN}/SMOKE_NEW_FILE"
  chown metastats:metastats "${ORIGIN}/SMOKE_NEW_FILE"
  g -C "${ORIGIN}" add -A
  g -C "${ORIGIN}" commit -qm "smoke: new commit"

  set +e
  bash /opt/meta-stats/deploy/update.sh > /tmp/update1.log 2>&1
  RC5=$?
  # Chinese output when config.env asks for it.
  cp -p /etc/meta-stats/config.env /tmp/config.env.bak
  echo 'META_STATS_LANG=zh' >> /etc/meta-stats/config.env
  bash /opt/meta-stats/deploy/update.sh > /tmp/update2.log 2>&1
  RC6=$?
  cp -p /tmp/config.env.bak /etc/meta-stats/config.env
  echo local-edit >> /opt/meta-stats/README.md
  bash /opt/meta-stats/deploy/update.sh > /tmp/update3.log 2>&1
  RC7=$?
  set -e
  g -C /opt/meta-stats checkout -q -- README.md
  sed 's/^/   | /' /tmp/update1.log
  check "u. update.sh exits 0" test "${RC5}" -eq 0
  check "u. update.sh pulled the new commit" test "$(g -C /opt/meta-stats rev-parse HEAD)" = "$(g -C "${ORIGIN}" rev-parse HEAD)"
  check "u. new commit listed" grep -q 'smoke: new commit' /tmp/update1.log
  check "u. MCP detected without --with-mcp" grep -q 'adding --with-mcp automatically' /tmp/update1.log
  check "u. empty config listed as must-do" grep -q 'Fill in the Meta settings' /tmp/update1.log
  check "u. unconfigured MCP listed as must-do" grep -q 'MCP server is installed but not configured' /tmp/update1.log
  check "u. summary printed" grep -q 'Update finished' /tmp/update1.log
  check "u. English by default" quiet sh -c '! grep -qP "[\x{4e00}-\x{9fff}]" /tmp/update1.log' 
  CRON="$(crontab -l -u metastats 2>/dev/null || true)"
  check "u. still exactly one cron block" test "$(grep -c '^# BEGIN meta-stats' <<<"${CRON}")" -eq 1
  check "u. second run exits 0" test "${RC6}" -eq 0
  check "u. second run: already up to date, in Chinese (META_STATS_LANG=zh)" grep -q '代码已是最新' /tmp/update2.log
  check "u. Chinese summary" grep -q '更新完成' /tmp/update2.log
  check "u. local edit: refuses (non-zero)" test "${RC7}" -ne 0
  check "u. local edit: explains" grep -q 'were changed in' /tmp/update3.log
else
  fail "u. could not install git for the update.sh test"
fi

set +e
META_STATS_USER=root bash /opt/meta-stats/deploy/install.sh > /tmp/root.log 2>&1
RC4=$?
set -e
check "g. META_STATS_USER=root exits non-zero" test "${RC4}" -ne 0

mkdir -p /home/tester/meta-stats
tar -C /home/tester/meta-stats -xf /repo.tar
set +e
bash /home/tester/meta-stats/deploy/install.sh > /tmp/home.log 2>&1
set -e
check "f. ProtectHome warning under /home" grep -q 'ProtectHome=yes' /tmp/home.log

echo "== ${IMAGE}: ${FAILS} failed check(s)"
[[ ${FAILS} -eq 0 ]]
