#!/usr/bin/env bash
# meta-stats one-step installer (covers deploy/install.md sections 2-4).
#
# Usage (on the VPS, as the normal login user): clone the repo yourself first
# (any URL, any directory), then run this script from inside the checkout:
#   git clone <your repo URL> meta-stats
#   cd meta-stats
#   sudo bash deploy/install.sh
#
# The checkout this script lives in is the install directory. The script never
# clones or pulls code. Safe to run again: every step checks what is already
# there and only fills in what is missing. It never asks for or writes any
# token, key or password.
#
# Optional environment variable:
#   META_STATS_USER    user that owns and runs everything (default: the user who ran sudo)

set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
DATA_DIR="/var/lib/meta-stats"
LOG_DIR="/var/log/meta-stats"
CONF_DIR="/etc/meta-stats"
CONF_FILE="${CONF_DIR}/config.env"
CRON_BEGIN="# BEGIN meta-stats (managed by deploy/install.sh)"
CRON_END="# END meta-stats"

step() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '\n    !!! %s\n' "$*" >&2; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

as_user() { runuser -u "${RUN_USER}" -- "$@"; }

# ---------------------------------------------------------------- 0. checks
step "Checking environment"
[[ "${EUID}" -eq 0 ]] || die "Please run with sudo: sudo bash deploy/install.sh"
[[ -f "${APP_DIR}/requirements.txt" && -d "${APP_DIR}/meta_stats" && -f "${APP_DIR}/config.env.example" ]] \
  || die "${APP_DIR} does not look like a meta-stats checkout. Clone the repo first and run deploy/install.sh from inside it."
info "Install directory: ${APP_DIR}"
command -v apt-get >/dev/null 2>&1 || die "Only Debian/Ubuntu (apt) is supported by this script. Follow deploy/install.md by hand."

RUN_USER="${META_STATS_USER:-${SUDO_USER:-root}}"
id "${RUN_USER}" >/dev/null 2>&1 || die "User '${RUN_USER}' does not exist."
RUN_GROUP="$(id -gn "${RUN_USER}")"
info "Everything will be owned by and run as: ${RUN_USER}:${RUN_GROUP}"
if [[ "${RUN_USER}" == "root" ]]; then
  warn "Running as root: the collector and your Meta token will run with root rights.
         A normal login user is safer: log in as that user and run 'sudo bash deploy/install.sh'."
fi

command -v python3 >/dev/null 2>&1 || die "python3 not found. Install Python 3.10+ first."
PY_VER="$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || die "Python ${PY_VER} found; meta-stats needs Python 3.10 or newer."
info "Python ${PY_VER} OK"

# ---------------------------------------------------------------- 1. packages
step "Installing system packages (only if missing)"
pkg_installed() { [[ "$(dpkg-query -W -f='${Status}' "$1" 2>/dev/null || true)" == "install ok installed" ]]; }
pkg_available() { apt-cache show "$1" >/dev/null 2>&1; }

VENV_PKG="python${PY_VER}-venv"
WANT=()
pkg_installed cron || WANT+=(cron)
pkg_installed ca-certificates || WANT+=(ca-certificates)
if ! pkg_installed "${VENV_PKG}" && ! pkg_installed python3-venv; then
  WANT+=("__venv__")
fi

if [[ ${#WANT[@]} -gt 0 ]]; then
  info "Running apt-get update"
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

if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
  if systemctl enable --now cron >/dev/null 2>&1; then
    info "cron service enabled"
  else
    warn "Could not enable the cron service; check 'systemctl status cron'."
  fi
fi

# ---------------------------------------------------------------- 2. directories
step "Creating directories"
mkdir -p "${DATA_DIR}/reports" "${LOG_DIR}" "${CONF_DIR}"
chown -R "${RUN_USER}:${RUN_GROUP}" "${DATA_DIR}" "${LOG_DIR}" "${CONF_DIR}"
chmod 750 "${CONF_DIR}"
info "${DATA_DIR}, ${LOG_DIR}, ${CONF_DIR} -> ${RUN_USER}"
# The checkout itself: make sure the run user owns it (for example after a clone
# done with sudo), but leave the root-owned MCP venv (install.md section 6) alone.
find "${APP_DIR}" -path "${APP_DIR}/.venv-mcp" -prune -o ! -user "${RUN_USER}" -exec chown "${RUN_USER}:${RUN_GROUP}" {} +
info "${APP_DIR} -> ${RUN_USER}"

# ---------------------------------------------------------------- 3. venv
step "Python virtual environment"
VENV="${APP_DIR}/.venv"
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
as_user "${VENV}/bin/pip" install -q -r "${APP_DIR}/requirements.txt"
info "Installed requirements.txt"
(cd "${APP_DIR}" && as_user "${VENV}/bin/python" -m meta_stats --help >/dev/null) \
  || die "meta_stats does not start; see the error above."
info "meta_stats starts OK"

# ---------------------------------------------------------------- 4. config
step "Config file"
if [[ -f "${CONF_FILE}" ]]; then
  info "${CONF_FILE} already exists; left unchanged"
else
  cp "${APP_DIR}/config.env.example" "${CONF_FILE}"
  info "Created ${CONF_FILE} from config.env.example"
fi
chown "${RUN_USER}:${RUN_GROUP}" "${CONF_FILE}"
chmod 600 "${CONF_FILE}"
info "Permissions: $(stat -c '%A %U' "${CONF_FILE}")"

# ---------------------------------------------------------------- 5. cron
step "Daily cron job"
# Debian/Ubuntu cron ignores CRON_TZ, so schedule at 15:00 UTC (07:00 PST / 08:00 PDT)
# converted to this server's own time zone.
CRON_HOUR="$(date -d '15:00 UTC' +%-H)"
printf -v Q_APP '%q' "${APP_DIR}"
printf -v Q_PY '%q' "${VENV}/bin/python"
CRON_LINE="0 ${CRON_HOUR} * * * cd ${Q_APP} && ${Q_PY} -m meta_stats --once >> ${LOG_DIR}/cron.log 2>&1"
CURRENT="$(crontab -u "${RUN_USER}" -l 2>/dev/null || true)"
CLEANED="$(printf '%s\n' "${CURRENT}" | sed "/^${CRON_BEGIN//\//\\/}\$/,/^${CRON_END}\$/d" | grep -v 'meta_stats --once' || true)"
{
  [[ -n "${CLEANED//[$'\n']/}" ]] && printf '%s\n' "${CLEANED}"
  printf '%s\n%s\n%s\n' "${CRON_BEGIN}" "${CRON_LINE}" "${CRON_END}"
} | crontab -u "${RUN_USER}" -
info "Installed for ${RUN_USER}: ${CRON_LINE}"
info "Server time zone: $(date +%Z); runs daily at ${CRON_HOUR}:00 server time (= 15:00 UTC)"

if [[ "${RUN_USER}" != "metastats" ]] && id metastats >/dev/null 2>&1 \
   && grep -q 'meta_stats' <<<"$(crontab -u metastats -l 2>/dev/null || true)"; then
  warn "User 'metastats' (from an earlier manual install) also has a meta-stats cron job.
         Remove it so the collector does not run twice: sudo crontab -r -u metastats"
fi

# TODO: read-only MCP server (install.md section 6) is not automated yet.

# ---------------------------------------------------------------- 6. check token
step "Checking the Meta token"
cfg_filled() { grep -Eq "^${1}=[\"']?[^[:space:]\"']" "${CONF_FILE}"; }
MISSING=()
for key in META_APP_ID META_APP_SECRET META_TOKEN FB_PAGE_ID; do
  cfg_filled "${key}" || MISSING+=("${key}")
done
TOKEN_OK=0
if [[ ${#MISSING[@]} -gt 0 ]]; then
  info "Not filled in yet: ${MISSING[*]}"
  info "Skipping --check-token until the config is filled in."
else
  info "Running: python -m meta_stats --check-token (as ${RUN_USER})"
  set +e
  (cd "${APP_DIR}" && as_user "${VENV}/bin/python" -m meta_stats --check-token) 2>&1 | sed 's/^/    | /'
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
info "Daily collection is scheduled for ${CRON_HOUR}:00 server time (crontab -l as ${RUN_USER})."
info "Reports go to ${DATA_DIR}/reports/, logs to ${LOG_DIR}/."
echo
if [[ ${TOKEN_OK} -eq 1 ]]; then
  echo "Optional: run one full collection now instead of waiting for the schedule:"
  echo "  cd ${Q_APP} && ${Q_PY} -m meta_stats --once"
else
  echo "Next steps:"
  echo "  1. Fill in your Meta app and token (Umami and SMTP are optional):"
  echo "       sudo -u ${RUN_USER} nano ${CONF_FILE}"
  echo "  2. Run this script again to check the token:  sudo bash ${Q_APP}/deploy/install.sh"
  echo "     or check it directly:  cd ${Q_APP} && ${Q_PY} -m meta_stats --check-token"
fi
if [[ "${RUN_USER}" != "$(id -un)" ]]; then
  echo "Run the python commands as ${RUN_USER} (not with sudo)."
fi
