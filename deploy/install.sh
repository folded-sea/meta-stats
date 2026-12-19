#!/usr/bin/env bash
# meta-stats installer for Debian / Ubuntu.
#
# Usage:
#   sudo git clone https://github.com/lishuai9584/meta-stats /opt/meta-stats
#   sudo bash /opt/meta-stats/deploy/install.sh              # collector only
#   sudo bash /opt/meta-stats/deploy/install.sh --with-mcp   # also the read-only MCP server
#
# The checkout this script lives in is the install directory (/opt/meta-stats is
# the recommended place). The script never clones or pulls code, never asks for
# and never writes any token, key or password, and is safe to run again: every
# step checks what is already there and only fills in what is missing.
#
# Layout it sets up:
#   <checkout>            code + .venv          metastats:metastats 755
#   /etc/meta-stats       config.env (600)      metastats:metastats 750
#   /var/lib/meta-stats   stats.db, reports/    metastats:metastats 750
#   /var/log/meta-stats   logs                  metastats:metastats 750
#
# Advanced: META_STATS_USER=<user> runs everything as an existing user instead of
# the dedicated 'metastats' system user (root is refused).

set -euo pipefail

usage() { sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

WITH_MCP=0
for arg in "$@"; do
  case "${arg}" in
    --with-mcp) WITH_MCP=1 ;;
    -h|--help) usage; exit 0 ;;
    *) printf 'Unknown option: %s\n\n' "${arg}" >&2; usage >&2; exit 2 ;;
  esac
done

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
DATA_DIR="/var/lib/meta-stats"
LOG_DIR="/var/log/meta-stats"
CONF_DIR="/etc/meta-stats"
CONF_FILE="${CONF_DIR}/config.env"
UTM_FILE="${CONF_DIR}/utm_map.csv"
VENV="${APP_DIR}/.venv"
MCP_VENV="${APP_DIR}/.venv-mcp"
MCP_USER="mcpstats"
MCP_CONF_DIR="/etc/meta-stats-mcp"
MCP_CONF_FILE="${MCP_CONF_DIR}/config.env"
MCP_DATA_DIR="/var/lib/meta-stats-mcp"
MCP_LOG_DIR="/var/log/meta-stats-mcp"
MCP_UNIT="/etc/systemd/system/meta-stats-mcp.service"
CRON_BEGIN="# BEGIN meta-stats (managed by deploy/install.sh)"
CRON_END="# END meta-stats"
NOLOGIN="/usr/sbin/nologin"

export PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

step() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '\n    !!! %s\n' "$*" >&2; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

as_user() { runuser -u "${RUN_USER}" -- "$@"; }
has_systemd() { command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; }
pkg_installed() { [[ "$(dpkg-query -W -f='${Status}' "$1" 2>/dev/null || true)" == "install ok installed" ]]; }
pkg_available() { apt-cache show "$1" >/dev/null 2>&1; }
cfg_filled() { grep -Eq "^${2}=[\"']?[^[:space:]\"']" "$1"; }
ensure_system_user() {
  if ! id "$1" >/dev/null 2>&1; then
    useradd --system --no-create-home --home-dir /nonexistent --shell "${NOLOGIN}" "$1"
    info "Created system user $1 (no login shell, no home)"
  else
    info "User $1 already exists"
  fi
}
strip_cron_block() {
  sed "/^${CRON_BEGIN//\//\\/}\$/,/^${CRON_END}\$/d"
}

# ---------------------------------------------------------------- 0. checks
step "Checking environment"
[[ "${EUID}" -eq 0 ]] || die "Please run with sudo: sudo bash ${APP_DIR}/deploy/install.sh"
[[ -f "${APP_DIR}/pyproject.toml" && -d "${APP_DIR}/meta_stats" && -f "${APP_DIR}/config.env.example" ]] \
  || die "${APP_DIR} does not look like a meta-stats checkout. Clone the repo first and run deploy/install.sh from it."
command -v apt-get >/dev/null 2>&1 || die "This script supports Debian/Ubuntu (apt) only. On other systems, follow the manual notes in docs/install.md."
info "Install directory: ${APP_DIR}"
case "${APP_DIR}/" in
  /home/*|/root/*)
    warn "The MCP service sets ProtectHome=yes and cannot see this directory. Put the checkout in /opt or /srv instead (recommended: /opt/meta-stats)." ;;
esac

RUN_USER="${META_STATS_USER:-metastats}"
[[ "${RUN_USER}" != "root" ]] || die "META_STATS_USER=root is not allowed: the collector and your Meta token must not run as root."
command -v python3 >/dev/null 2>&1 || die "python3 not found. Install Python 3.10+ first."
PY_VER="$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || die "Python ${PY_VER} found; meta-stats needs Python 3.10 or newer."
info "Python ${PY_VER} OK"

# ---------------------------------------------------------------- 1. packages
step "System packages (installed only if missing)"
VENV_PKG="python${PY_VER}-venv"
WANT=()
pkg_installed cron || WANT+=(cron)
pkg_installed ca-certificates || WANT+=(ca-certificates)
if ! pkg_installed "${VENV_PKG}" && ! pkg_installed python3-venv; then
  WANT+=("__venv__")
fi
if [[ ${#WANT[@]} -gt 0 ]]; then
  info "apt-get update"
  DEBIAN_FRONTEND=noninteractive apt-get update -qq
  INSTALL=()
  for p in "${WANT[@]}"; do
    if [[ "$p" == "__venv__" ]]; then
      if pkg_available "${VENV_PKG}"; then INSTALL+=("${VENV_PKG}"); else INSTALL+=(python3-venv); fi
    else
      INSTALL+=("$p")
    fi
  done
  info "apt-get install ${INSTALL[*]}"
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${INSTALL[@]}" >/dev/null
else
  info "cron, ca-certificates and ${VENV_PKG} already installed"
fi
if has_systemd; then
  if systemctl enable --now cron >/dev/null 2>&1; then info "cron service enabled"; else warn "Could not enable cron; check 'systemctl status cron'."; fi
fi

# ---------------------------------------------------------------- 2. user and directories
step "User and directories"
if [[ -n "${META_STATS_USER:-}" ]]; then
  id "${RUN_USER}" >/dev/null 2>&1 || die "META_STATS_USER=${RUN_USER} does not exist."
  info "Using existing user ${RUN_USER} (META_STATS_USER)"
else
  ensure_system_user "${RUN_USER}"
fi
RUN_GROUP="$(id -gn "${RUN_USER}")"

mkdir -p "${DATA_DIR}/reports" "${LOG_DIR}" "${CONF_DIR}"
chown "${RUN_USER}:${RUN_GROUP}" "${DATA_DIR}" "${DATA_DIR}/reports" "${LOG_DIR}" "${CONF_DIR}"
chmod 750 "${DATA_DIR}" "${LOG_DIR}" "${CONF_DIR}"
# The checkout: owned by the run user, except the root-owned MCP venv.
find "${APP_DIR}" -path "${MCP_VENV}" -prune -o ! -user "${RUN_USER}" -exec chown "${RUN_USER}:${RUN_GROUP}" {} +
chmod 755 "${APP_DIR}"
info "${APP_DIR} -> ${RUN_USER}:${RUN_GROUP} 755"
info "${CONF_DIR}, ${DATA_DIR}, ${LOG_DIR} -> ${RUN_USER}:${RUN_GROUP} 750"

# ---------------------------------------------------------------- 3. python
step "Python virtual environment"
if [[ -d "${VENV}" ]] && ! { [[ -x "${VENV}/bin/pip" ]] && "${VENV}/bin/python" -c 'import sys' >/dev/null 2>&1; }; then
  info "Found an incomplete ${VENV} (no pip); recreating it"
  rm -rf -- "${VENV}"
fi
if [[ ! -d "${VENV}" ]]; then
  as_user python3 -m venv "${VENV}"
  info "Created ${VENV}"
fi
[[ -x "${VENV}/bin/pip" ]] || die "pip is missing in ${VENV}. Try: sudo apt-get install ${VENV_PKG}"
as_user "${VENV}/bin/pip" install -q --upgrade pip

# Build one wheel from a clean copy of the checkout, so no build files land in the
# repo, then install it (not editable) into the venv(s).
BUILD_DIR="$(mktemp -d)"
trap 'rm -rf -- "${BUILD_DIR}"' EXIT
tar -C "${APP_DIR}" --exclude=./.git --exclude=./.venv --exclude=./.venv-mcp -cf - . | tar -C "${BUILD_DIR}" -xf -
mkdir -p "${BUILD_DIR}/dist"
chown -R "${RUN_USER}:${RUN_GROUP}" "${BUILD_DIR}"
(cd / && as_user "${VENV}/bin/pip" wheel -q --no-deps -w "${BUILD_DIR}/dist" "${BUILD_DIR}") >/dev/null
WHEEL="$(ls "${BUILD_DIR}"/dist/meta_stats-*.whl)"
(cd / && as_user "${VENV}/bin/pip" install -q "${WHEEL}")
(cd / && as_user "${VENV}/bin/pip" install -q --force-reinstall --no-deps "${WHEEL}")
info "Installed $(basename "${WHEEL}") into ${VENV}"
(cd / && as_user "${VENV}/bin/meta-stats" --help >/dev/null) || die "meta-stats does not start; see the error above."
info "${VENV}/bin/meta-stats starts OK"
COLLECT_CMD="${VENV}/bin/meta-stats"

# ---------------------------------------------------------------- 4. config
step "Config"
if [[ -f "${CONF_FILE}" ]]; then
  info "${CONF_FILE} already exists; left unchanged"
else
  cp "${APP_DIR}/config.env.example" "${CONF_FILE}"
  info "Created ${CONF_FILE} from config.env.example"
fi
chown "${RUN_USER}:${RUN_GROUP}" "${CONF_FILE}"
chmod 600 "${CONF_FILE}"
info "${CONF_FILE}: $(stat -c '%A %U:%G' "${CONF_FILE}")"
if [[ -f "${UTM_FILE}" ]]; then
  info "${UTM_FILE} already exists; left unchanged"
else
  cp "${APP_DIR}/utm_map.csv.example" "${UTM_FILE}"
  chown "${RUN_USER}:${RUN_GROUP}" "${UTM_FILE}"
  chmod 640 "${UTM_FILE}"
  info "Created ${UTM_FILE} from utm_map.csv.example"
fi

# ---------------------------------------------------------------- 5. cron
step "Daily cron job"
# Debian/Ubuntu cron ignores CRON_TZ, so schedule 15:00 UTC (07:00 PST / 08:00 PDT)
# converted to this server's own time zone.
CRON_HOUR="$(date -d '15:00 UTC' +%-H)"
CRON_LINE="0 ${CRON_HOUR} * * * ${COLLECT_CMD} --once >> ${LOG_DIR}/cron.log 2>&1"
CURRENT="$(crontab -u "${RUN_USER}" -l 2>/dev/null || true)"
CLEANED="$(printf '%s\n' "${CURRENT}" | strip_cron_block | grep -v -e 'meta_stats --once' -e 'meta-stats --once' || true)"
{
  if [[ -n "${CLEANED//[$'\n']/}" ]]; then printf '%s\n' "${CLEANED}"; fi
  printf '%s\n%s\n%s\n' "${CRON_BEGIN}" "${CRON_LINE}" "${CRON_END}"
} | crontab -u "${RUN_USER}" -
info "Installed for ${RUN_USER}: ${CRON_LINE}"
info "Server time zone $(date +%Z): runs daily at ${CRON_HOUR}:00 server time (= 15:00 UTC)"
# An earlier version of this script installed the job for the login user; remove that copy.
if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "${RUN_USER}" && "${SUDO_USER}" != "root" ]]; then
  OLD="$(crontab -u "${SUDO_USER}" -l 2>/dev/null || true)"
  if grep -qF "${CRON_BEGIN}" <<<"${OLD}"; then
    printf '%s\n' "${OLD}" | strip_cron_block | crontab -u "${SUDO_USER}" -
    info "Removed an older meta-stats cron block from ${SUDO_USER}'s crontab"
  fi
fi

# ---------------------------------------------------------------- 6. MCP (optional)
MCP_READY=0
if [[ ${WITH_MCP} -eq 1 ]]; then
  step "Read-only MCP server (--with-mcp)"
  ensure_system_user "${MCP_USER}"
  # Exactly one extra group: the collector's group, so it can read stats.db. No login user's group.
  usermod -G "${RUN_GROUP}" "${MCP_USER}"
  info "${MCP_USER} groups: $(id -nG "${MCP_USER}")"

  if [[ -d "${MCP_VENV}" ]] && [[ ! -x "${MCP_VENV}/bin/pip" ]]; then
    info "Found an incomplete ${MCP_VENV}; recreating it"
    rm -rf -- "${MCP_VENV}"
  fi
  [[ -d "${MCP_VENV}" ]] || python3 -m venv "${MCP_VENV}"
  "${MCP_VENV}/bin/pip" install -q --upgrade pip
  (cd / && "${MCP_VENV}/bin/pip" install -q "${WHEEL}[mcp]")
  (cd / && "${MCP_VENV}/bin/pip" install -q --force-reinstall --no-deps "${WHEEL}")
  chown -R root:root "${MCP_VENV}"
  info "${MCP_VENV} (root-owned) ready"

  mkdir -p "${MCP_CONF_DIR}" "${MCP_DATA_DIR}" "${MCP_LOG_DIR}"
  if [[ -f "${MCP_CONF_FILE}" ]]; then
    info "${MCP_CONF_FILE} already exists; left unchanged"
  else
    cp "${APP_DIR}/config.mcp.env.example" "${MCP_CONF_FILE}"
    info "Created ${MCP_CONF_FILE} from config.mcp.env.example"
  fi
  chown -R "${MCP_USER}:${MCP_USER}" "${MCP_CONF_DIR}" "${MCP_DATA_DIR}" "${MCP_LOG_DIR}"
  chmod 700 "${MCP_CONF_DIR}" "${MCP_DATA_DIR}"
  chmod 750 "${MCP_LOG_DIR}"
  chmod 600 "${MCP_CONF_FILE}"

  sed "s#@REPO_DIR@#${APP_DIR}#g" "${APP_DIR}/deploy/meta-stats-mcp.service" > "${MCP_UNIT}"
  chmod 644 "${MCP_UNIT}"
  info "Wrote ${MCP_UNIT} (WorkingDirectory=${APP_DIR})"

  if cfg_filled "${MCP_CONF_FILE}" MCP_DOMAIN && cfg_filled "${MCP_CONF_FILE}" MCP_PASSWORD_HASH; then
    MCP_READY=1
  fi
  if has_systemd; then
    systemctl daemon-reload
    systemctl enable meta-stats-mcp >/dev/null 2>&1
    info "meta-stats-mcp enabled"
    if [[ ${MCP_READY} -eq 1 ]]; then
      systemctl restart meta-stats-mcp
      info "meta-stats-mcp (re)started: $(systemctl is-active meta-stats-mcp || true)"
    else
      info "MCP_DOMAIN / MCP_PASSWORD_HASH not filled in yet; not starting the service."
    fi
  else
    info "No systemd here; skipped enable/start."
  fi
fi

# ---------------------------------------------------------------- 7. check token
step "Checking the Meta token"
MISSING=()
for key in META_APP_ID META_APP_SECRET META_TOKEN FB_PAGE_ID; do
  cfg_filled "${CONF_FILE}" "${key}" || MISSING+=("${key}")
done
TOKEN_OK=0
if [[ ${#MISSING[@]} -gt 0 ]]; then
  info "Not filled in yet: ${MISSING[*]}"
  info "Skipping --check-token until the config is filled in."
else
  info "Running --check-token as ${RUN_USER}"
  set +e
  (cd / && as_user "${VENV}/bin/meta-stats" --check-token) 2>&1 | sed 's/^/    | /'
  CHECK_RC=${PIPESTATUS[0]}
  set -e
  if [[ ${CHECK_RC} -eq 0 ]]; then
    TOKEN_OK=1
    info "Token check passed."
  else
    warn "Token check failed (exit ${CHECK_RC}); see the output above and fix ${CONF_FILE}."
  fi
fi

# ---------------------------------------------------------------- done
printf '\n==> Done. Installed in %s\n' "${APP_DIR}"
info "Daily collection at ${CRON_HOUR}:00 server time (sudo crontab -l -u ${RUN_USER})."
info "Reports: ${DATA_DIR}/reports/   Logs: ${LOG_DIR}/"
echo
echo "Next steps:"
if [[ ${TOKEN_OK} -eq 1 ]]; then
  echo "  - Optional: run one collection now instead of waiting:"
  echo "      sudo -u ${RUN_USER} ${VENV}/bin/meta-stats --once"
else
  echo "  1. Fill in your Meta app and token (Umami and SMTP are optional):"
  echo "       sudoedit ${CONF_FILE}"
  echo "  2. Check the token (or just run this script again):"
  echo "       sudo -u ${RUN_USER} ${VENV}/bin/meta-stats --check-token"
fi
if [[ ${WITH_MCP} -eq 1 && ${MCP_READY} -eq 0 ]]; then
  echo "  MCP server:"
  echo "    a. Password hash:  sudo ${MCP_VENV}/bin/meta-stats-mcp hash-password"
  echo "    b. Optional TOTP:  ${MCP_VENV}/bin/python -c 'import pyotp; print(pyotp.random_base32())'"
  echo "    c. Fill in MCP_DOMAIN and MCP_PASSWORD_HASH:  sudoedit ${MCP_CONF_FILE}"
  echo "    d. Start it:  sudo systemctl start meta-stats-mcp   (or run this script again with --with-mcp)"
fi
