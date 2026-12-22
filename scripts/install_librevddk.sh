#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)
#
# Gives a server that runs from its source tree the VDDK transport: builds LibreVDDK, installs it where the server
# looks for it (librevddk/ next to the launcher's folder), and builds abr-vmdk-tool again against its headers.
#
#   LIBREVDDK_DIR        the librevddk checkout, by default next to this repository; cloned when it is missing
#   ABR_DISK_TOOLS_DIR   the abr-disk-tools checkout, by default the one the launcher comes from

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LAUNCHER="${ALTASTOR_DISK_TOOL_PATH:-${REPO_ROOT}/tools/abr-vmdk-tool/abr-vmdk-tool.sh}"
LIBREVDDK_DIR="${LIBREVDDK_DIR:-${REPO_ROOT}/../librevddk}"

die() {
  echo "$*" >&2
  exit 1
}

run_as_root() {
  if [[ "${EUID}" -eq 0 ]]; then "$@"; else sudo "$@"; fi
}

install_build_tools() {
  local missing=() command
  for command in git make gcc cmake; do
    command -v "${command}" >/dev/null 2>&1 || missing+=("${command}")
  done
  command -v go >/dev/null 2>&1 || missing+=(golang-go)
  [[ "${#missing[@]}" -eq 0 ]] && return
  command -v apt-get >/dev/null 2>&1 || die "Missing: ${missing[*]}"
  run_as_root apt-get update
  run_as_root apt-get install -y "${missing[@]}"
}

fetch_librevddk() {
  [[ -f "${LIBREVDDK_DIR}/Makefile" ]] && return
  local origin
  origin="$(git -C "${REPO_ROOT}" remote get-url origin)"
  git clone "${origin/abr-core/librevddk}" "${LIBREVDDK_DIR}"
}

build_librevddk() {
  # LibreVDDK can need a newer Go than the distribution's: go then fetches that version itself.
  GOTOOLCHAIN="${GOTOOLCHAIN:-auto}" make -C "${LIBREVDDK_DIR}" lib
}

install_library() {
  local target source="${LIBREVDDK_DIR}/build/lib"
  target="$(dirname "$(dirname "${LAUNCHER}")")/librevddk/lib64"
  mkdir -p "${target}"
  # Renamed into place, so that a disk tool that has the old file loaded keeps it.
  install -m 0755 "${source}/libvixDiskLib.so.8.0.3" "${target}/libvixDiskLib.so.8.0.3.new"
  mv -f "${target}/libvixDiskLib.so.8.0.3.new" "${target}/libvixDiskLib.so.8.0.3"
  ln -sfn libvixDiskLib.so.8.0.3 "${target}/libvixDiskLib.so.8"
  ln -sfn libvixDiskLib.so.8 "${target}/libvixDiskLib.so"
  echo "LibreVDDK: ${target}/libvixDiskLib.so"
}

tool_has_vddk() {
  local help
  help="$("${LAUNCHER}" backup --help 2>&1)" || true
  [[ "${help}" == *"(default: vddk)"* ]]
}

build_disk_tool() {
  local build sources
  build="$(dirname "$(dirname "${LAUNCHER}")")"
  if [[ -z "${ABR_DISK_TOOLS_DIR:-}" && -f "${build}/CMakeCache.txt" ]]; then
    sources="$(sed -n 's/^CMAKE_HOME_DIRECTORY:INTERNAL=//p' "${build}/CMakeCache.txt")"
  else
    sources="${ABR_DISK_TOOLS_DIR:-${REPO_ROOT}/../abr-disk-tools}"
    build="${sources}/build-linux"
  fi
  [[ -f "${sources}/CMakePresets.json" ]] || die "No abr-disk-tools checkout at ${sources}; set ABR_DISK_TOOLS_DIR."
  (
    cd "${sources}"
    cmake --preset linux -B "${build}" -DVDDK_DIR="$(cd "${LIBREVDDK_DIR}" && pwd)" -DABR_DISK_WITH_VDDK=ON
    cmake --build "${build}" --target abr-vmdk-tool
  )
  tool_has_vddk || die "Built abr-vmdk-tool in ${build}/bin, but ${LAUNCHER} does not run it: link that folder's launcher in its place."
}

[[ -f "${LAUNCHER}" ]] || die "abr-vmdk-tool not found: ${LAUNCHER}. Build abr-disk-tools and link it there first (README.md)."
# The server follows a linked launcher too, and looks for librevddk/ from where the launcher really is.
LAUNCHER="$(readlink -f "${LAUNCHER}")"
install_build_tools
fetch_librevddk
LIBREVDDK_DIR="$(cd "${LIBREVDDK_DIR}" && pwd)"
build_librevddk
install_library
if tool_has_vddk; then
  echo "abr-vmdk-tool has the VDDK transport already."
else
  build_disk_tool
fi
echo "Done. New backup sessions use LibreVDDK while no other VDDK library is chosen; the server needs no restart."
