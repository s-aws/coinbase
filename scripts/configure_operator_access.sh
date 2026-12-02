#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
config_directory="${project_root}/.local"
config_file="${config_directory}/operator-access.env"

usage() {
    cat <<'EOF'
Usage:
  ./scripts/configure_operator_access.sh
  ./scripts/configure_operator_access.sh --check

Configures private Tailscale Serve HTTPS/WSS access to the loopback-only
operator listener and writes the detected identity/origin contract to
.local/operator-access.env. Set OPERATOR_TAILSCALE_LOGIN to authorize a login
other than the Tailscale owner of this node. Funnel is never configured.
EOF
}

fail() {
    printf 'operator access setup: %s\n' "$*" >&2
    exit 1
}

mode="apply"
case "${1:-}" in
    "")
        ;;
    --check)
        mode="check"
        ;;
    --help|-h)
        usage
        exit 0
        ;;
    *)
        usage >&2
        fail "unknown argument: ${1}"
        ;;
esac
[[ "$#" -le 1 ]] || {
    usage >&2
    fail "too many arguments"
}

command -v tailscale >/dev/null 2>&1 || {
    fail "tailscale is required for remote browser access"
}

if [[ "${mode}" == "check" ]]; then
    [[ -f "${config_file}" && ! -L "${config_file}" \
        && -r "${config_file}" && -O "${config_file}" ]] || {
        fail "${config_file} is missing, unsafe, or not owned by this user; run this script without --check"
    }
    [[ "$(stat -c '%a' "${config_file}")" == "600" ]] || {
        fail "${config_file} must be owned by this user with mode 0600"
    }
    # This file is generated locally by the apply path below and is mode 0600.
    # shellcheck disable=SC1090
    source "${config_file}"
fi

python_bin="${VENV_DIR:-${project_root}/.venv}/bin/python3.14"
[[ -x "${python_bin}" ]] || {
    command -v python3 >/dev/null 2>&1 || {
        fail "Python is required to validate Tailscale state"
    }
    python_bin="$(command -v python3)"
}

dashboard_port="${DASHBOARD_SERVER_PORT:-8765}"
[[ "${dashboard_port}" =~ ^[0-9]+$ ]] || {
    fail "DASHBOARD_SERVER_PORT must be an integer"
}
(( dashboard_port >= 1 && dashboard_port <= 65535 )) || {
    fail "DASHBOARD_SERVER_PORT must be between 1 and 65535"
}

status_json="$(tailscale status --json)" || {
    fail "could not read Tailscale status"
}
mapfile -t discovered < <(
    "${python_bin}" -c '
import json, sys
status = json.load(sys.stdin)
self_node = status.get("Self") or {}
if not self_node.get("Online"):
    raise SystemExit("Tailscale node is not online")
dns_name = str(self_node.get("DNSName") or "").rstrip(".")
if not dns_name:
    raise SystemExit("Tailscale node has no MagicDNS name")
user_id = str(self_node.get("UserID") or "")
login = str((status.get("User") or {}).get(user_id, {}).get("LoginName") or "")
if not login:
    raise SystemExit("Tailscale node owner login is unavailable")
addresses = self_node.get("TailscaleIPs") or []
ipv4 = next((value for value in addresses if ":" not in value), "")
print(dns_name)
print(login)
print(ipv4)
' <<<"${status_json}"
)
[[ "${#discovered[@]}" -eq 3 ]] || {
    fail "Tailscale identity discovery returned incomplete data"
}
tailscale_dns_name="${discovered[0]}"
node_login="${discovered[1]}"
tailscale_ipv4="${discovered[2]}"
operator_login="${OPERATOR_TAILSCALE_LOGIN:-${OPERATOR_ALLOWED_TAILSCALE_LOGINS:-${node_login}}}"
[[ "${operator_login}" =~ ^[^[:space:],]+$ ]] || {
    fail "OPERATOR_TAILSCALE_LOGIN must be one nonempty login without whitespace or commas"
}
operator_origin="https://${tailscale_dns_name}"
expected_proxy="http://127.0.0.1:${dashboard_port}"

assert_no_funnel() {
    local serve_config
    serve_config="$({
        tailscale debug localapi GET /localapi/v0/serve-config
    } 2>/dev/null)" || {
        fail "could not inspect the authoritative Tailscale Serve/Funnel state"
    }
    "${python_bin}" -c '
import json, sys
document = json.load(sys.stdin)
allow_funnel = document.get("AllowFunnel")
if allow_funnel is None:
    raise SystemExit(0)
if not isinstance(allow_funnel, dict):
    raise SystemExit("unexpected AllowFunnel state")
if any(value is not False for value in allow_funnel.values()):
    raise SystemExit("Tailscale Funnel is configured; reset it before continuing")
' <<<"${serve_config}" || fail "public Funnel exposure is forbidden"
}

assert_no_funnel

verify_serve() {
    local serve_status
    serve_status="$(tailscale serve status --json)" || return 1
    "${python_bin}" -c '
import json, sys
expected_proxy, expected_host = sys.argv[1:]
document = json.load(sys.stdin)
serialized = json.dumps(document, sort_keys=True)
if expected_proxy not in serialized or expected_host not in serialized:
    raise SystemExit(1)
' "${expected_proxy}" "${tailscale_dns_name}" <<<"${serve_status}"
}

configure_serve() {
    local first_error
    if first_error="$(
        tailscale serve --bg --yes "${dashboard_port}" 2>&1
    )"; then
        return
    fi

    if [[ "$(id -u)" -eq 0 ]]; then
        fail "Tailscale Serve configuration failed: ${first_error}"
    fi

    local current_user configured_operator
    current_user="$(id -un)"
    configured_operator="$(
        tailscale debug prefs 2>/dev/null \
            | "${python_bin}" -c '
import json, sys
value = (json.load(sys.stdin).get("OperatorUser") or "").strip()
print(value)
' 2>/dev/null
    )" || {
        fail "Tailscale Serve configuration failed: ${first_error}"
    }
    if [[ -n "${configured_operator}" \
        && "${configured_operator}" != "${current_user}" ]]; then
        fail "Tailscale operator is ${configured_operator}; refusing to replace it with ${current_user}"
    fi
    if [[ "${configured_operator}" != "${current_user}" ]]; then
        command -v sudo >/dev/null 2>&1 || {
            fail "Tailscale operator permission is required; run 'tailscale set --operator=${current_user}' as root"
        }
        printf 'Granting %s persistent Tailscale operator permission (sudo may prompt)...\n' \
            "${current_user}"
        sudo tailscale set --operator="${current_user}" >/dev/null || {
            fail "could not grant Tailscale operator permission to ${current_user}"
        }
    fi
    tailscale serve --bg --yes "${dashboard_port}" >/dev/null || {
        fail "Tailscale Serve configuration failed after operator setup"
    }
}

if [[ "${mode}" == "apply" ]]; then
    existing_serve="$(tailscale serve status --json)" || {
        fail "could not inspect Tailscale Serve state"
    }
    if [[ "${existing_serve}" != "{}" ]] && ! verify_serve; then
        fail "an unrelated Tailscale Serve configuration already exists"
    fi
    if ! verify_serve; then
        configure_serve
    fi
    verify_serve || fail "Tailscale Serve did not retain the expected proxy"

    mkdir -p "${config_directory}"
    chmod 700 "${config_directory}"
    temporary_file="$(mktemp "${config_directory}/operator-access.env.XXXXXX")"
    cleanup_temporary() {
        if [[ -n "${temporary_file:-}" && -e "${temporary_file}" ]]; then
            rm -f -- "${temporary_file}"
        fi
    }
    trap cleanup_temporary EXIT
    chmod 600 "${temporary_file}"
    {
        printf '# Generated by scripts/configure_operator_access.sh\n'
        printf 'DASHBOARD_SERVER_HOST=%q\n' '127.0.0.1'
        printf 'DASHBOARD_SERVER_PORT=%q\n' "${dashboard_port}"
        printf 'OPERATOR_ALLOWED_TAILSCALE_LOGINS=%q\n' "${operator_login}"
        printf 'OPERATOR_ALLOWED_ORIGINS=%q\n' "${operator_origin}"
        printf 'OPERATOR_CONSOLE_URL=%q\n' "${operator_origin}/"
    } >"${temporary_file}"
    mv -f -- "${temporary_file}" "${config_file}"
    temporary_file=""
    trap - EXIT
else
    [[ "${DASHBOARD_SERVER_HOST:-}" == "127.0.0.1" ]] || {
        fail "saved dashboard host is not loopback"
    }
    [[ "${DASHBOARD_SERVER_PORT:-}" == "${dashboard_port}" ]] || {
        fail "saved dashboard port does not match ${dashboard_port}"
    }
    [[ "${OPERATOR_ALLOWED_TAILSCALE_LOGINS:-}" == "${operator_login}" ]] || {
        fail "saved Tailscale login does not match the configured operator"
    }
    [[ "${OPERATOR_ALLOWED_ORIGINS:-}" == "${operator_origin}" ]] || {
        fail "saved browser origin does not match this Tailscale node"
    }
    verify_serve || fail "Tailscale Serve proxy is missing or inconsistent"
fi

assert_no_funnel

printf 'Operator access ready: %s/ -> %s (login=%s, tailnet-ip=%s)\n' \
    "${operator_origin}" \
    "${expected_proxy}" \
    "${operator_login}" \
    "${tailscale_ipv4}"
printf 'Tailnet policy must restrict tcp:443 on this node to that operator.\n'
