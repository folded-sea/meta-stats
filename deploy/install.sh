#!/usr/bin/env bash
# meta-stats one-step installer (covers deploy/install.md sections 2-4).
#
# Usage (on the VPS, as the normal login user):
#   curl -fsSLo install.sh https://raw.githubusercontent.com/lishuai9584/meta-stats/main/deploy/install.sh
#   sudo bash install.sh
#
# Safe to run again: every step checks what is already there and only fills in
# what is missing. It never asks for or writes any token, key or password.
#
# Optional environment variables:
#   META_STATS_REPO    git URL to clone (default: public HTTPS repo)
#   META_STATS_BRANCH  branch to clone (default: main)
#   META_STATS_USER    user that owns and runs everything (default: the user who ran sudo)

set -euo pipefail

REPO_URL="${META_STATS_REPO:-https://github.com/lishuai9584/meta-stats.git}"
BRANCH="${META_STATS_BRANCH:-main}"
APP_DIR="/opt/meta-stats"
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
[[ "${EUID}" -eq 0 ]] || die "Please run with sudo: sudo bash install.sh"
command -v apt-get >/dev/null 2>&1 || die "Only Debian/Ubuntu (apt) is supported by this script. Follow deploy/install.md by hand."

RUN_USER="${META_STATS_USER:-${SUDO_USER:-root}}"
id "${RUN_USER}" >/dev/null 2>&1 || die "User '${RUN_USER}' does not exist."
RUN_GROUP="$(id -gn "${RUN_USER}")"
info "Everything will be owned by and run as: ${RUN_USER}:${RUN_GROUP}"
if [[ "${RUN_USER}" == "root" ]]; then
  warn "Running as root: the collector and your Meta token will run with root rights.
         A normal login user is safer: log in as that user and run 'sudo bash install.sh'."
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
pkg_installed git || WANT+=(git)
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
  info "git, cron and ${VENV_PKG} already installed"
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
mkdir -p "${APP_DIR}" "${DATA_DIR}/reports" "${LOG_DIR}" "${CONF_DIR}"
chown -R "${RUN_USER}:${RUN_GROUP}" "${DATA_DIR}" "${LOG_DIR}" "${CONF_DIR}"
# /opt/meta-stats: take ownership, but leave the root-owned MCP venv (install.md section 6) alone.
find "${APP_DIR}" -path "${APP_DIR}/.venv-mcp" -prune -o -exec chown "${RUN_USER}:${RUN_GROUP}" {} +
chmod 750 "${CONF_DIR}"
info "${APP_DIR}, ${DATA_DIR}, ${LOG_DIR}, ${CONF_DIR} -> ${RUN_USER}"

# ---------------------------------------------------------------- 3. code
step "Getting the code"
if [[ -d "${APP_DIR}/.git" ]]; then
  if [[ -n "$(as_user git -C "${APP_DIR}" status --porcelain --untracked-files=no)" ]]; then
    warn "Local edits found in ${APP_DIR} (for example utm_map.csv); skipping 'git pull' so nothing is lost."
  elif as_user git -C "${APP_DIR}" pull --ff-only -q; then
    info "Updated to $(as_user git -C "${APP_DIR}" log -1 --format='%h %s')"
  else
    warn "git pull failed; continuing with the code already in ${APP_DIR}."
  fi
elif [[ -z "$(ls -A "${APP_DIR}")" ]]; then
  as_user git clone -q --branch "${BRANCH}" "${REPO_URL}" "${APP_DIR}"
  info "Cloned ${REPO_URL} (${BRANCH})"
else
  die "${APP_DIR} is not empty and is not a git checkout. Move it away and run again."
fi

# ---------------------------------------------------------------- 4. venv
step "Python virtual environment"
VENV="${APP_DIR}/.venv"
if [[ -d "${VENV}" ]] && ! { [[ -x "${VENV}/bin/pip" ]] && "${VENV}/bin/python" -c 'import sys' >/dev/null 2>&1; }; then
  info "Found an incomplete ${VENV} (no pip); recreating it"
  rm -rf "${APP_DIR}/.venv"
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

# ---------------------------------------------------------------- 5. config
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

# ---------------------------------------------------------------- 6. cron
step "Daily cron job"
# Debian/Ubuntu cron ignores CRON_TZ, so schedule at 15:00 UTC (07:00 PST / 08:00 PDT)
# converted to this server's own time zone.
CRON_HOUR="$(date -d '15:00 UTC' +%-H)"
CRON_LINE="0 ${CRON_HOUR} * * * cd ${APP_DIR} && ${VENV}/bin/python -m meta_stats --once >> ${LOG_DIR}/cron.log 2>&1"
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

# ---------------------------------------------------------------- done
cat <<MSG

==> Done.

Next steps:
  1. Edit the config and fill in your Meta app and token (Umami and SMTP are optional):
       nano ${CONF_FILE}
  2. Check the token, then run one full collection:
       cd ${APP_DIR} && ${VENV}/bin/python -m meta_stats --check-token
       cd ${APP_DIR} && ${VENV}/bin/python -m meta_stats --once
     Reports go to ${DATA_DIR}/reports/, logs to ${LOG_DIR}/.
MSG
if [[ "${RUN_USER}" != "$(id -un)" ]]; then
  echo "  Run these as ${RUN_USER} (not with sudo)."
fi
