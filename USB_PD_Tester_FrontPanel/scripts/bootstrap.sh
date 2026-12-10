#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SDK_DIR="${ROOT_DIR}/vendor/PY32F0xx_Firmware"
REPO_URL="https://github.com/OpenPuya/PY32F0xx_Firmware.git"
SDK_COMMIT="$(sed -n 's/^commit=//p' "${ROOT_DIR}/sdk.lock" | head -n 1)"

if [[ -z "${SDK_COMMIT}" ]]; then
    echo "sdk.lock does not contain commit=..." >&2
    exit 1
fi

if ! command -v git >/dev/null 2>&1; then
    echo "Git is required. Install Git and retry." >&2
    exit 1
fi

if [[ -d "${SDK_DIR}/.git" ]]; then
    git -C "${SDK_DIR}" remote set-url origin "${REPO_URL}"
else
    if [[ -e "${SDK_DIR}" ]] && [[ -n "$(find "${SDK_DIR}" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null)" ]]; then
        echo "SDK directory exists but is not a Git checkout: ${SDK_DIR}" >&2
        echo "Move it aside, then rerun this script." >&2
        exit 1
    fi
    mkdir -p "${SDK_DIR}"
    git -C "${SDK_DIR}" init
    git -C "${SDK_DIR}" remote add origin "${REPO_URL}"
fi

git -C "${SDK_DIR}" fetch --depth 1 origin "${SDK_COMMIT}"
git -C "${SDK_DIR}" checkout --detach FETCH_HEAD

echo "Puya SDK ready at: ${SDK_DIR}"
echo "Pinned commit: ${SDK_COMMIT}"
