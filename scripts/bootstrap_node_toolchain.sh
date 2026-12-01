#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
checksums_file="${project_root}/scripts/node_toolchain_checksums.sha256"
node_version="$(tr -d '[:space:]' < "${project_root}/.node-version")"
expected_node="v${node_version}"
expected_npm="$(
    sed -n 's/.*"packageManager": "npm@\([^"]*\)".*/\1/p' \
        "${project_root}/package.json"
)"
toolchain_root="${COINBASE_NODE_TOOLCHAIN_DIR:-${project_root}/.local/node-toolchain}"
toolchain_bin="${toolchain_root}/bin"
install_temp=""

usage() {
    cat <<'EOF'
Usage:
  ./scripts/bootstrap_node_toolchain.sh

Uses an already-correct Node/npm toolchain when available. Otherwise downloads
the repository-pinned official Linux Node archive, verifies its tracked SHA-256
digest, and installs it under .local/node-toolchain without sudo. If the host
lacks libatomic, the helper verifies and extracts the pinned Rocky Linux runtime
package into that same user-owned toolchain.
EOF
}

fail() {
    printf 'Node toolchain bootstrap: %s\n' "$*" >&2
    exit 1
}

cleanup_install_temp() {
    if [[ -n "${install_temp}" && -d "${install_temp}" ]]; then
        case "${install_temp}" in
            "${toolchain_root}"/.install.*)
                find "${install_temp}" -depth -delete
                ;;
            *)
                printf 'Node toolchain bootstrap: refusing unexpected cleanup target: %s\n' \
                    "${install_temp}" >&2
                ;;
        esac
    fi
}
trap cleanup_install_temp EXIT

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
    usage
    exit 0
fi
[[ "$#" -eq 0 ]] || {
    usage >&2
    fail "this command does not accept arguments"
}

[[ -n "${node_version}" ]] || fail ".node-version is empty"
[[ -n "${expected_npm}" ]] || fail "package.json does not declare packageManager npm"
[[ -r "${checksums_file}" ]] || fail "checksum manifest is missing: ${checksums_file}"

toolchain_ready() {
    local actual_node actual_npm
    command -v node >/dev/null 2>&1 || return 1
    command -v npm >/dev/null 2>&1 || return 1
    actual_node="$(node --version 2>/dev/null || true)"
    [[ "${actual_node}" == "${expected_node}" ]] || return 1
    actual_npm="$(npm --version 2>/dev/null || true)"
    [[ "${actual_npm}" == "${expected_npm}" ]]
}

if [[ -x "${toolchain_bin}/node" ]]; then
    export PATH="${toolchain_bin}:${PATH}"
fi
if toolchain_ready; then
    printf 'Pinned Node toolchain already available: %s, npm %s (%s).\n' \
        "${expected_node}" "${expected_npm}" "$(command -v node)"
    exit 0
fi

[[ "$(uname -s)" == "Linux" ]] || fail "automatic installation supports Linux only"
case "$(uname -m)" in
    x86_64)
        node_platform="linux-x64"
        rpm_platform="x86_64"
        ;;
    aarch64|arm64)
        node_platform="linux-arm64"
        rpm_platform="aarch64"
        ;;
    *)
        fail "unsupported Linux architecture: $(uname -m)"
        ;;
esac

for required_command in awk basename curl find flock grep install ln mktemp mv \
    sed sha256sum tar tr uname xz; do
    command -v "${required_command}" >/dev/null 2>&1 || {
        fail "${required_command} is required to install the pinned Node toolchain"
    }
done

node_archive="node-v${node_version}-${node_platform}.tar.xz"
node_directory="node-v${node_version}-${node_platform}"
node_sha256="$(
    awk -v artifact="${node_archive}" '$2 == artifact { print $1 }' \
        "${checksums_file}"
)"
[[ "${node_sha256}" =~ ^[0-9a-f]{64}$ ]] || {
    fail "no pinned SHA-256 digest for ${node_archive}"
}

install -d -m 0755 "${toolchain_root}"
exec 9>"${toolchain_root}/.install.lock"
flock 9

if [[ -x "${toolchain_bin}/node" ]]; then
    export PATH="${toolchain_bin}:${PATH}"
fi
if toolchain_ready; then
    printf 'Pinned Node toolchain already available: %s, npm %s (%s).\n' \
        "${expected_node}" "${expected_npm}" "$(command -v node)"
    exit 0
fi

install_temp="$(mktemp -d "${toolchain_root}/.install.XXXXXX")"
node_url="https://nodejs.org/dist/v${node_version}/${node_archive}"
printf 'Downloading pinned Node.js %s for %s...\n' "${node_version}" "${node_platform}"
curl --proto '=https' --tlsv1.2 --fail --location --silent --show-error \
    "${node_url}" --output "${install_temp}/${node_archive}"
(
    cd "${install_temp}"
    printf '%s  %s\n' "${node_sha256}" "${node_archive}" | \
        sha256sum --check --strict
)

install -d -m 0755 "${install_temp}/stage"
tar --extract --xz --file "${install_temp}/${node_archive}" \
    --directory "${install_temp}/stage" --no-same-owner
staged_node_root="${install_temp}/stage/${node_directory}"
staged_node_binary="${staged_node_root}/bin/node"
[[ -x "${staged_node_binary}" ]] || fail "Node archive is missing bin/node"
install -d -m 0755 "${staged_node_root}/runtime-lib"

node_version_output=""
node_error_file="${install_temp}/node.stderr"
if node_version_output="$("${staged_node_binary}" --version 2>"${node_error_file}")"; then
    :
elif grep -q 'libatomic\.so\.1' "${node_error_file}"; then
    for required_command in cpio rpm2cpio rpmkeys; do
        command -v "${required_command}" >/dev/null 2>&1 || {
            fail "${required_command} is required because this host lacks libatomic.so.1"
        }
    done
    libatomic_rpm="libatomic-14.4.1-5.el10_3.${rpm_platform}.rpm"
    libatomic_sha256="$(
        awk -v artifact="${libatomic_rpm}" '$2 == artifact { print $1 }' \
            "${checksums_file}"
    )"
    [[ "${libatomic_sha256}" =~ ^[0-9a-f]{64}$ ]] || {
        fail "no pinned SHA-256 digest for ${libatomic_rpm}"
    }
    libatomic_url="https://download.rockylinux.org/pub/rocky/10.3/BaseOS/${rpm_platform}/os/Packages/l/${libatomic_rpm}"
    printf 'Host libatomic is unavailable; downloading the pinned Rocky Linux runtime...\n'
    curl --proto '=https' --tlsv1.2 --fail --location --silent --show-error \
        "${libatomic_url}" --output "${install_temp}/${libatomic_rpm}"
    (
        cd "${install_temp}"
        printf '%s  %s\n' "${libatomic_sha256}" "${libatomic_rpm}" | \
            sha256sum --check --strict
    )
    rpmkeys --checksig --verbose "${install_temp}/${libatomic_rpm}" \
        >"${install_temp}/libatomic-signature.txt" 2>&1 || {
        fail "Rocky Linux rejected the libatomic RPM signature"
    }
    grep -q 'Signature.*: OK' "${install_temp}/libatomic-signature.txt" || {
        fail "Rocky Linux libatomic RPM signature was not verified"
    }
    install -d -m 0755 "${install_temp}/libatomic-root"
    (
        cd "${install_temp}/libatomic-root"
        rpm2cpio "${install_temp}/${libatomic_rpm}" | cpio -idm --quiet
    )
    mapfile -t libatomic_candidates < <(
        find "${install_temp}/libatomic-root" -type f \
            -name 'libatomic.so.1.*' -print
    )
    [[ "${#libatomic_candidates[@]}" -eq 1 ]] || {
        fail "libatomic RPM did not contain exactly one versioned runtime library"
    }
    libatomic_name="$(basename "${libatomic_candidates[0]}")"
    install -m 0755 "${libatomic_candidates[0]}" \
        "${staged_node_root}/runtime-lib/${libatomic_name}"
    ln -sfn "${libatomic_name}" \
        "${staged_node_root}/runtime-lib/libatomic.so.1"
    node_version_output="$(
        LD_LIBRARY_PATH="${staged_node_root}/runtime-lib${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}" \
            "${staged_node_binary}" --version
    )"
else
    sed -n '1,8p' "${node_error_file}" >&2
    fail "the verified Node binary could not start"
fi

[[ "${node_version_output}" == "${expected_node}" ]] || {
    fail "verified archive reported ${node_version_output:-no version}; expected ${expected_node}"
}
staged_npm_version="$(
    LD_LIBRARY_PATH="${staged_node_root}/runtime-lib${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}" \
        "${staged_node_binary}" \
        "${staged_node_root}/lib/node_modules/npm/bin/npm-cli.js" --version
)"
[[ "${staged_npm_version}" == "${expected_npm}" ]] || {
    fail "Node archive bundled npm ${staged_npm_version}; expected ${expected_npm}"
}
printf '%s\n' "${node_sha256}" >"${staged_node_root}/.archive-sha256"

node_target="${toolchain_root}/${node_directory}"
if [[ -e "${node_target}" || -L "${node_target}" ]]; then
    case "${node_target}" in
        "${toolchain_root}"/node-v*-linux-*)
            find "${node_target}" -depth -delete
            ;;
        *)
            fail "refusing unexpected replacement target: ${node_target}"
            ;;
    esac
fi
mv "${staged_node_root}" "${node_target}"

install -d -m 0755 "${toolchain_bin}"
wrapper_temp="${install_temp}/node-wrapper"
printf '%s\n' \
    '#!/usr/bin/env bash' \
    'set -euo pipefail' \
    '' \
    'toolchain_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"' \
    "node_root=\"\${toolchain_root}/${node_directory}\"" \
    'node_lib="${node_root}/runtime-lib"' \
    'if [[ -n "${LD_LIBRARY_PATH:-}" ]]; then' \
    '    export LD_LIBRARY_PATH="${node_lib}:${LD_LIBRARY_PATH}"' \
    'else' \
    '    export LD_LIBRARY_PATH="${node_lib}"' \
    'fi' \
    'exec "${node_root}/bin/node" "$@"' \
    >"${wrapper_temp}"
chmod 0755 "${wrapper_temp}"
mv "${wrapper_temp}" "${toolchain_bin}/node"
ln -sfn "../${node_directory}/bin/npm" "${toolchain_bin}/npm"
ln -sfn "../${node_directory}/bin/npx" "${toolchain_bin}/npx"
if [[ -e "${node_target}/bin/corepack" ]]; then
    ln -sfn "../${node_directory}/bin/corepack" "${toolchain_bin}/corepack"
fi

export PATH="${toolchain_bin}:${PATH}"
toolchain_ready || fail "installed Node toolchain failed its exact-version preflight"
printf 'Installed pinned Node toolchain: %s, npm %s (%s).\n' \
    "${expected_node}" "${expected_npm}" "${toolchain_root}"
