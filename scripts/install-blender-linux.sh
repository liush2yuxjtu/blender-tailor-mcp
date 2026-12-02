#!/usr/bin/env bash
set -euo pipefail

BLENDER_MAJOR_MINOR="${BLENDER_MAJOR_MINOR:-4.2}"
BLENDER_VERSION="${BLENDER_VERSION:-4.2.23}"
TARBALL="blender-${BLENDER_VERSION}-linux-x64.tar.xz"
URL="https://download.blender.org/release/Blender${BLENDER_MAJOR_MINOR}/${TARBALL}"
INSTALL_DIR="${HOME}/.local/opt"
BIN_DIR="${HOME}/.local/bin"

mkdir -p "${INSTALL_DIR}" "${BIN_DIR}"

if [ ! -x "${INSTALL_DIR}/blender-${BLENDER_VERSION}-linux-x64/blender" ]; then
  TMP_DIR="$(mktemp -d)"
  trap 'rm -rf "${TMP_DIR}"' EXIT
  echo "Downloading ${URL}..."
  curl -fL -o "${TMP_DIR}/${TARBALL}" "${URL}"
  echo "Extracting to ${INSTALL_DIR}..."
  tar -xf "${TMP_DIR}/${TARBALL}" -C "${INSTALL_DIR}"
fi

ln -sfn "${INSTALL_DIR}/blender-${BLENDER_VERSION}-linux-x64/blender" "${BIN_DIR}/blender"
"${BIN_DIR}/blender" --background --version
