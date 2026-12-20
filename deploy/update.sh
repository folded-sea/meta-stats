#!/usr/bin/env bash
# meta-stats one-command update (Debian / Ubuntu). On the server, run just this:
#
#   sudo bash /opt/meta-stats/deploy/update.sh
#
# It pulls the latest code, reinstalls (adding --with-mcp when the MCP server is
# already installed), runs a health check and lists what is OK, what you must do
# and what is optional. Config, data and the cron job are kept; safe to re-run.
#
# Output language: English, or Chinese when META_STATS_LANG=zh is set in
# /etc/meta-stats/config.env (or in the environment), or the locale is zh_*.

set -euo pipefail

# Everything runs inside main(), which bash reads completely before running it,
# so the git pull below can safely replace this file while it runs.
main() {
  ui_lang_init
  local APP_DIR CONF_FILE DATA_DIR LOG_DIR VENV MCP_VENV MCP_UNIT MCP_CONF_FILE
  APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
  CONF_FILE="/etc/meta-stats/config.env"
  DATA_DIR="/var/lib/meta-stats"
  LOG_DIR="/var/log/meta-stats"
  VENV="${APP_DIR}/.venv"
  MCP_VENV="${APP_DIR}/.venv-mcp"
  MCP_UNIT="/etc/systemd/system/meta-stats-mcp.service"
  MCP_CONF_FILE="/etc/meta-stats-mcp/config.env"

  local WITH_MCP=0 PULLED_FROM=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --with-mcp) WITH_MCP=1 ;;
      --pulled-from) PULLED_FROM="${2:-}"; shift ;;  # internal: set when re-run after a pull
      -h|--help) usage; return 0 ;;
      *) printf '%s %s\n\n' "$(t '未知选项：' 'Unknown option:')" "$1" >&2; usage >&2; return 2 ;;
    esac
    shift
  done

  # ------------------------------------------------------------ 0. checks
  [[ "${EUID}" -eq 0 ]] || die "$(t '请加 sudo 运行：' 'Run it with sudo: ')sudo bash ${APP_DIR}/deploy/update.sh"
  [[ -f "${APP_DIR}/deploy/install.sh" ]] || die "$(t "${APP_DIR} 不像 meta-stats 的安装目录。" "${APP_DIR} does not look like a meta-stats install.")"
  command -v git >/dev/null 2>&1 || die "$(t '没有 git。先装：' 'git is missing. Install it first: ')sudo apt-get install -y git"
  [[ -d "${APP_DIR}/.git" ]] || die "$(t "${APP_DIR} 不是 git 克隆，没法自动拉取代码。请按 ${DOC_INSTALL} 第 2 节用 git clone 重新安装。" "${APP_DIR} is not a git clone, so it cannot pull updates. Reinstall with git clone as in section 2 of ${DOC_INSTALL}.")"

  # The checkout belongs to the user that runs the collector (install.sh sets that up).
  local OWNER RUN_USER
  OWNER="$(stat -c '%U' "${APP_DIR}")"
  if [[ "${OWNER}" == "root" ]]; then
    RUN_USER="${META_STATS_USER:-metastats}"
  else
    RUN_USER="${OWNER}"
    # Keep the same user on reinstall if it is not the default one.
    [[ "${RUN_USER}" == "metastats" ]] || export META_STATS_USER="${RUN_USER}"
  fi

  # ------------------------------------------------------------ 1. pull
  local OLD NEW
  if [[ -z "${PULLED_FROM}" ]]; then
    step "1/3 $(t '拉取最新代码' 'Pull the latest code')"
    if [[ -n "$(as_user "${OWNER}" git -C "${APP_DIR}" status --porcelain --untracked-files=no)" ]]; then
      as_user "${OWNER}" git -C "${APP_DIR}" status --short --untracked-files=no | sed 's/^/    /'
      die "$(t "${APP_DIR} 里有人改过上面这些文件，为了不覆盖它们，本次没有更新。
       看改了什么：sudo -u ${OWNER} git -C ${APP_DIR} diff
       确定不要这些改动：sudo -u ${OWNER} git -C ${APP_DIR} checkout -- .   然后重新运行本命令" \
"The files above were changed in ${APP_DIR}. Nothing was updated, so your changes are not overwritten.
       See the changes: sudo -u ${OWNER} git -C ${APP_DIR} diff
       To drop them: sudo -u ${OWNER} git -C ${APP_DIR} checkout -- .   then run this command again")"
    fi
    OLD="$(as_user "${OWNER}" git -C "${APP_DIR}" rev-parse HEAD)"
    as_user "${OWNER}" git -C "${APP_DIR}" pull --ff-only -q \
      || die "$(t '拉取代码失败（见上面 git 的报错）。常见原因：服务器连不上 GitHub，或本地分支和远端分叉。' 'git pull failed (see the git error above). Usually the server cannot reach GitHub, or the local branch has diverged from the remote.')"
    NEW="$(as_user "${OWNER}" git -C "${APP_DIR}" rev-parse HEAD)"
    if [[ "${NEW}" != "${OLD}" ]]; then
      # Continue with the freshly pulled version of this script.
      local args=(--pulled-from "${OLD}")
      [[ ${WITH_MCP} -eq 0 ]] || args+=(--with-mcp)
      exec bash "${APP_DIR}/deploy/update.sh" "${args[@]}"
    fi
  else
    OLD="${PULLED_FROM}"
    NEW="$(as_user "${OWNER}" git -C "${APP_DIR}" rev-parse HEAD)"
  fi
  if [[ "${NEW}" == "${OLD}" ]]; then
    info "$(t "代码已是最新（$(short "${NEW}")）。仍会重新安装一遍，确保环境完整。" "Already up to date ($(short "${NEW}")). Reinstalling anyway to make sure everything is in place.")"
  else
    info "$(t '已更新：' 'Updated: ')$(short "${OLD}") -> $(short "${NEW}")$(t '，新提交：' '. New commits:')"
    as_user "${OWNER}" git -C "${APP_DIR}" log --oneline --no-decorate -n 15 "${OLD}..${NEW}" | sed 's/^/      /'
  fi

  # ------------------------------------------------------------ 2. reinstall
  step "2/3 $(t '重新安装（通常 1–2 分钟）' 'Reinstall (usually 1–2 minutes)')"
  if [[ ${WITH_MCP} -eq 0 ]] && [[ -f "${MCP_UNIT}" || -d "${MCP_VENV}" ]]; then
    WITH_MCP=1
    info "$(t '检测到已装 MCP 服务，自动带上 --with-mcp' 'MCP server found, adding --with-mcp automatically')"
  fi
  local INSTALL_LOG="${LOG_DIR}/update-install.log"
  mkdir -p "${LOG_DIR}"
  local install_args=()
  [[ ${WITH_MCP} -eq 0 ]] || install_args+=(--with-mcp)
  if ! bash "${APP_DIR}/deploy/install.sh" "${install_args[@]}" > "${INSTALL_LOG}" 2>&1; then
    tail -n 40 "${INSTALL_LOG}" | sed 's/^/    | /'
    die "$(t '重新安装失败，上面是最后 40 行。完整日志：' 'Reinstall failed; above are the last 40 lines. Full log: ')${INSTALL_LOG}"
  fi
  info "$(t '完成。安装脚本的完整输出在 ' 'Done. The installer output is in ')${INSTALL_LOG}"

  # ------------------------------------------------------------ 3. health check
  step "3/3 $(t '健康检查' 'Health check')"
  local OK=() MUST=() OPTIONAL=()
  local CRON_HOUR
  CRON_HOUR="$(date -d '15:00 UTC' +%-H)"

  if (cd / && as_user "${RUN_USER}" "${VENV}/bin/meta-stats" --help >/dev/null 2>&1); then
    OK+=("$(t 'meta-stats 命令能正常启动' 'The meta-stats command starts')")
  else
    MUST+=("$(t 'meta-stats 命令启动失败。看原因：' 'The meta-stats command fails to start. See why: ')sudo -u ${RUN_USER} ${VENV}/bin/meta-stats --help")
  fi

  local missing=() key
  for key in META_APP_ID META_APP_SECRET META_TOKEN FB_PAGE_ID; do
    cfg_filled "${CONF_FILE}" "${key}" || missing+=("${key}")
  done
  local TOKEN_OK=0
  if [[ ${#missing[@]} -gt 0 ]]; then
    MUST+=("$(t "填写 Meta 配置（还缺 ${missing[*]}）：sudoedit ${CONF_FILE}，填完再运行一次本命令" "Fill in the Meta settings (missing ${missing[*]}): sudoedit ${CONF_FILE}, then run this command again")")
  else
    local out rc=0
    out="$(cd / && as_user "${RUN_USER}" "${VENV}/bin/meta-stats" --check-token 2>&1)" || rc=$?
    if [[ ${rc} -eq 0 ]]; then
      TOKEN_OK=1
      OK+=("$(t 'Meta 令牌有效（到期：' 'Meta token is valid (expires: ')$(sed -n 's/^expires_at: //p' <<<"${out}" | head -n 1)$(t '）' ')')")
    else
      MUST+=("$(t "Meta 令牌有问题，按 ${DOC_META} 换新令牌后填进 ${CONF_FILE}。检查输出：" "The Meta token has a problem. Get a new one as in ${DOC_META} and put it in ${CONF_FILE}. Check output:")
         ${out//$'\n'/$'\n'         }")
    fi
  fi

  if grep -q 'meta-stats --once' <<<"$(crontab -u "${RUN_USER}" -l 2>/dev/null || true)"; then
    OK+=("$(t "定时任务在：每天服务器时间 ${CRON_HOUR}:00 自动采集（= UTC 15:00，太平洋时间 7:00，夏令时 8:00）" "Cron job in place: collects daily at ${CRON_HOUR}:00 server time (= 15:00 UTC, 7:00 Pacific, 8:00 during daylight saving time)")")
  else
    MUST+=("$(t '没找到定时任务。重新运行一次本命令；还不行就看 ' 'No cron job found. Run this command again; if it is still missing, see ')${INSTALL_LOG}")
  fi

  if [[ -f "${DATA_DIR}/stats.db" ]]; then
    OK+=("$(t '数据库最近一次写入：' 'Database last written: ')$(date -d "@$(stat -c '%Y' "${DATA_DIR}/stats.db")" '+%F %H:%M %Z')")
  fi

  if [[ ${WITH_MCP} -eq 1 ]]; then
    check_mcp
  fi

  # ------------------------------------------------------------ summary
  printf '\n==================== %s ====================\n' "$(t '更新完成' 'Update finished')"
  if [[ "${NEW}" == "${OLD}" ]]; then
    printf '%s %s%s\n' "$(t '版本：' 'Version:')" "$(short "${NEW}")" "$(t '（没有新代码）' ' (no new code)')"
  else
    printf '%s %s -> %s\n' "$(t '版本：' 'Version:')" "$(short "${OLD}")" "$(short "${NEW}")"
  fi
  printf '\n%s\n' "$(t '正常：' 'OK:')"
  local line
  for line in "${OK[@]}"; do printf '  ✓ %s\n' "${line}"; done
  printf '\n%s\n' "$(t '必须做：' 'Must do:')"
  if [[ ${#MUST[@]} -eq 0 ]]; then
    printf '  %s\n' "$(t '无。到这里就结束了，不用再执行别的命令。' 'Nothing. You are done; no other command is needed.')"
  else
    local i=1
    for line in "${MUST[@]}"; do printf '  %d. %s\n' "${i}" "${line}"; i=$((i + 1)); done
  fi
  if [[ ${TOKEN_OK} -eq 1 ]]; then
    OPTIONAL+=("$(t "想马上看到最新数字，就现在采集一次（不跑也行，每天 ${CRON_HOUR}:00 会自动采集）：" "To see the latest numbers now, collect once (it also runs by itself daily at ${CRON_HOUR}:00):")
       sudo -u ${RUN_USER} ${VENV}/bin/meta-stats --once")
  fi
  if [[ ${#OPTIONAL[@]} -gt 0 ]]; then
    printf '\n%s\n' "$(t '可选（不做也没关系）：' 'Optional (fine to skip):')"
    for line in "${OPTIONAL[@]}"; do printf '  - %s\n' "${line}"; done
  fi
  return 0
}

# Adds the MCP server's state to OK / MUST (uses main's variables).
check_mcp() {
  if ! { cfg_filled "${MCP_CONF_FILE}" MCP_DOMAIN && cfg_filled "${MCP_CONF_FILE}" MCP_PASSWORD_HASH; }; then
    MUST+=("$(t "MCP 服务装好了但还没配置，所以没有启动：按 ${DOC_INSTALL} 第 5 节填 ${MCP_CONF_FILE}" "The MCP server is installed but not configured, so it is not running: fill in ${MCP_CONF_FILE} as in section 5 of ${DOC_INSTALL}")")
    return 0
  fi
  if ! command -v systemctl >/dev/null 2>&1 || [[ ! -d /run/systemd/system ]]; then
    OK+=("$(t 'MCP 已配置（这台机器没有 systemd，跳过服务检查）' 'MCP is configured (no systemd on this machine, service check skipped)')")
    return 0
  fi
  if ! systemctl is-active --quiet meta-stats-mcp; then
    MUST+=("$(t 'MCP 服务没在运行。看原因：' 'The MCP service is not running. See why: ')sudo journalctl -u meta-stats-mcp -n 50 --no-pager")
    return 0
  fi
  local host port code="" _
  host="$(cfg_value "${MCP_CONF_FILE}" MCP_HOST)"; host="${host:-127.0.0.1}"
  port="$(cfg_value "${MCP_CONF_FILE}" MCP_PORT)"; port="${port:-8787}"
  if ! command -v curl >/dev/null 2>&1; then
    OK+=("$(t 'MCP 服务在运行（没有 curl，跳过接口检查）' 'The MCP service is running (no curl, endpoint check skipped)')")
    return 0
  fi
  # Freshly restarted: give it a few seconds to bind.
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "http://${host}:${port}/mcp" || true)"
    [[ "${code}" == "000" ]] || break
    sleep 1
  done
  if [[ "${code}" == "401" ]]; then
    OK+=("$(t "MCP 服务在运行，本机接口正常（${host}:${port} 返回 401 = 要求登录，这是对的）" "The MCP service is running and answers locally (${host}:${port} returns 401 = sign-in required, as expected)")")
  else
    MUST+=("$(t "MCP 服务在运行，但本机接口 http://${host}:${port}/mcp 返回 ${code}（应为 401）。看原因：" "The MCP service is running, but http://${host}:${port}/mcp returns ${code} (expected 401). See why: ")sudo journalctl -u meta-stats-mcp -n 50 --no-pager")
  fi
}

usage() {
  ui_lang_init
  t '用法：sudo bash /opt/meta-stats/deploy/update.sh [--with-mcp]

拉取最新代码 -> 重新安装（已装 MCP 服务就自动带上 --with-mcp）-> 健康检查
-> 列出「正常」「必须做」「可选」。配置、数据和定时任务都保留，可以重复运行。

选项：
  --with-mcp   第一次加装只读 MCP 服务时才用；已经装过的会自动检测，不用加
  -h, --help   显示本说明
' 'Usage: sudo bash /opt/meta-stats/deploy/update.sh [--with-mcp]

Pulls the latest code -> reinstalls (adds --with-mcp when the MCP server is
already installed) -> health check -> lists what is OK, what you must do and
what is optional. Config, data and the cron job are kept; safe to re-run.

Options:
  --with-mcp   only when adding the read-only MCP server for the first time;
               an installed one is detected without it
  -h, --help   show this help

Output is in English; set META_STATS_LANG=zh in /etc/meta-stats/config.env for Chinese.
'
}
step() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die() { printf '\n%s %s\n' "$(t '错误：' 'Error:')" "$*" >&2; exit 1; }
# Output language: META_STATS_LANG from the environment, else from config.env, else the
# locale; zh* gives Chinese, anything else English. Also picks the matching docs.
ui_lang_init() {
  [[ -z "${UI_LANG:-}" ]] || return 0
  local v="${META_STATS_LANG:-}"
  [[ -n "${v}" ]] || v="$(cfg_value /etc/meta-stats/config.env META_STATS_LANG 2>/dev/null || true)"
  [[ -n "${v}" ]] || v="${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}"
  if [[ "${v}" == zh* ]]; then
    UI_LANG=zh; DOC_INSTALL=docs/install.zh-CN.md; DOC_META=docs/meta-setup.zh-CN.md
  else
    UI_LANG=en; DOC_INSTALL=docs/install.md; DOC_META=docs/meta-setup.md
  fi
}
t() { if [[ "${UI_LANG:-en}" == zh ]]; then printf '%s' "$1"; else printf '%s' "$2"; fi; }
short() { printf '%s' "${1:0:7}"; }
as_user() {  # as_user <user> <command...>
  local u="$1"; shift
  if [[ "${u}" == "root" ]]; then "$@"; else runuser -u "${u}" -- "$@"; fi
}
cfg_filled() { [[ -f "$1" ]] && grep -Eq "^${2}=[\"']?[^[:space:]\"']" "$1"; }
cfg_value() { [[ -f "$1" ]] || return 0; grep -E "^${2}=" "$1" | tail -n 1 | cut -d= -f2- | tr -d "\"' "; }

main "$@"
exit $?
