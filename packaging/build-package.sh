#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Builds the server package for Debian 13 (amd64) from this checkout and the ones beside it:
#
#   packaging/build-package.sh [STEP...]
#
# Steps, all of them in this order when none is named:
#   web         the web console                                                    abr-webui
#   tools       abr-vmdk-tool and nbdkit-abr-plugin                                abr-disk-tools, librevddk (headers)
#   vhdx        abr-vhdx-tool.exe, which the server copies to the Hyper-V hosts    abr-disk-tools
#   agent       abr-agent.msi, the backup agent for Windows                        abr-disk-tools
#   librevddk   the library abr-vmdk-tool reads VMware disks with                  librevddk
#   deb         the package from all of that, with the Python modules the server needs
#
# Settings:
#   SOURCES_DIR   the folder with the abr-webui, abr-disk-tools and librevddk checkouts (default: beside this one)
#   BUILD_DIR     where everything is built (default: build/package)
#   VERSION       the package's version, like 26.12.1 (default: 26.11+<commits>.g<commit>)
#   JOBS          how many compilers run at a time (default: one per processor)
#
# The result is in BUILD_DIR/release: sys-protect-server_amd64.deb, install.sh and SHA256SUMS.
# packaging/build-deps.sh installs what the build needs.

set -euo pipefail
umask 022

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCES_DIR="$(cd "${SOURCES_DIR:-${REPO_ROOT}/..}" && pwd)"
BUILD_DIR="$(realpath -m "${BUILD_DIR:-${REPO_ROOT}/build/package}")"
JOBS="${JOBS:-$(nproc)}"
BASE_VERSION=26.11
PYTHON=/usr/bin/python3

WEBUI="${SOURCES_DIR}/abr-webui"
DISK_TOOLS="${SOURCES_DIR}/abr-disk-tools"
LIBREVDDK="${SOURCES_DIR}/librevddk"
# What the steps before "deb" leave for it
OUT="${BUILD_DIR}/out"

die() { echo "$*" >&2; exit 1; }
say() { printf '\n== %s\n' "$*"; }

package_version() {
  local version="${VERSION:-}"
  if [[ -z "${version}" ]]; then
    version="${BASE_VERSION}+$(git -C "${REPO_ROOT}" rev-list --count HEAD).g$(git -C "${REPO_ROOT}" rev-parse --short=7 HEAD)"
  fi
  [[ "${version}" =~ ^[0-9][A-Za-z0-9.+~]*$ ]] || die "'${version}' is no package version."
  echo "${version}"
}

# The leading numbers of the version, for the tools, which take up to four of them.
tool_version() {
  package_version | grep -Eo '^[0-9]+(\.[0-9]+){0,3}'
}

# Every run stages in a new folder, so nothing of an earlier build gets into the package.
new_stage() {
  local stage
  stage="$(mktemp -d "${BUILD_DIR}/stage-$1.XXXXXX")"
  chmod 0755 "${stage}"
  echo "${stage}"
}

build_web() {
  say "Web console"
  [[ -f "${WEBUI}/package.json" ]] || die "No abr-webui checkout at ${WEBUI}."
  local stage
  stage="$(new_stage web)"
  tar -C "${WEBUI}" --exclude=./node_modules --exclude=./dist --exclude=./.git -cf - . | tar -C "${stage}" -xf -
  (cd "${stage}" && npm ci --no-audit --no-fund && npm run build)
  ln -sfn "${stage}/dist" "${OUT}/web"
}

configure_disk_tools() {
  [[ -f "${DISK_TOOLS}/abr-disk-lib/vsphere-soap-lib/CMakeLists.txt" ]] || \
    die "The submodules of ${DISK_TOOLS} are missing: git -C ${DISK_TOOLS} submodule update --init --recursive"
  cmake -S "${DISK_TOOLS}" -G Ninja -DCMAKE_BUILD_TYPE=Release -DABR_BACKUP_BUILD_UNIT_TESTS=OFF \
    -DABR_VERSION="$(tool_version)" -DABR_VERSION_STRING="$(package_version)" "$@"
}

build_tools() {
  say "abr-vmdk-tool and nbdkit-abr-plugin"
  [[ -f "${LIBREVDDK}/include/vixDiskLib.h" ]] || die "No librevddk checkout at ${LIBREVDDK}."
  configure_disk_tools -B "${BUILD_DIR}/tools" -DABR_TARGET=linux -DABR_ENABLED_TOOLS=vmdk \
    -DABR_BUILD_NBDKIT_PLUGIN=ON -DVDDK_DIR="${LIBREVDDK}" -DABR_DISK_WITH_VDDK=ON
  cmake --build "${BUILD_DIR}/tools" --parallel "${JOBS}"
  cmake --install "${BUILD_DIR}/tools" --prefix "${OUT}/tools" --strip
}

build_vhdx() {
  say "abr-vhdx-tool.exe"
  configure_disk_tools -B "${BUILD_DIR}/vhdx" -DABR_TARGET=windows-cross -DABR_ENABLED_TOOLS=vhdx
  cmake --build "${BUILD_DIR}/vhdx" --parallel "${JOBS}"
  cmake --install "${BUILD_DIR}/vhdx" --prefix "${OUT}/vhdx" --strip
}

build_agent() {
  say "abr-agent.msi"
  cmake -S "${DISK_TOOLS}/agent" -B "${BUILD_DIR}/agent" -G Ninja -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_TOOLCHAIN_FILE="${DISK_TOOLS}/cmake/mingw-w64-x86_64.cmake"
  cmake --build "${BUILD_DIR}/agent" --parallel "${JOBS}"
  install -D -m 0644 "${BUILD_DIR}/agent/abr-agent.msi" "${OUT}/agent/abr-agent.msi"
}

build_librevddk() {
  say "LibreVDDK"
  local target="${OUT}/librevddk"
  # LibreVDDK can need a newer Go than the distribution's: go then fetches that version itself.
  GOTOOLCHAIN="${GOTOOLCHAIN:-auto}" make -C "${LIBREVDDK}" lib
  install -D -m 0755 "${LIBREVDDK}/build/lib/libvixDiskLib.so.8.0.3" "${target}/lib64/libvixDiskLib.so.8.0.3"
  ln -sfn libvixDiskLib.so.8.0.3 "${target}/lib64/libvixDiskLib.so.8"
  ln -sfn libvixDiskLib.so.8 "${target}/lib64/libvixDiskLib.so"
  install -m 0644 "${LIBREVDDK}/LICENSE" "${LIBREVDDK}/NOTICE" "${LIBREVDDK}/THIRD-PARTY-NOTICES" "${target}/"
}

# A virtual environment made by hand: "python3 -m venv" would write this machine's paths into it.
install_python_modules() {
  local venv="$1" version site modules
  version="$("${PYTHON}" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
  [[ "${version}" == 3.13 ]] || die "The package is for Debian 13 and its Python 3.13; ${PYTHON} is ${version}."
  site="${venv}/lib/python${version}/site-packages"
  modules="$(new_stage modules)"
  # Kerberos sign-in to Hyper-V hosts: its modules are compiled here, against the Kerberos library.
  "${PYTHON}" -m venv "${modules}/pip"
  "${modules}/pip/bin/pip" install --quiet --no-compile --target "${modules}/site" \
    -r "${REPO_ROOT}/python/requirements.txt" 'pyspnego[kerberos]'
  mkdir -p "${venv}/bin" "${site}"
  # Without the modules' own programs, which name this machine's Python.
  tar -C "${modules}/site" --exclude=./bin -cf - . | tar -C "${site}" -xf -
  ln -s /usr/bin/python3.13 "${venv}/bin/python"
  printf 'home = /usr/bin\ninclude-system-site-packages = false\nversion = %s\n' "${version}" > "${venv}/pyvenv.cfg"
  # Lets "abr" find the server's code from any folder.
  echo /opt/altastor-backup > "${site}/altastor-backup.pth"
}

shared_library_packages() {
  local root="$1" scratch files=() file
  scratch="$(new_stage shlibdeps)"
  # The libraries inside Python wheels come with the wheels; only what is built here is looked at.
  while IFS= read -r file; do
    files+=("-e${file}")
  done < <(find "${root}/opt/altastor-backup" -type f \( -name abr-vmdk-tool -o -name nbdkit-abr-plugin.so \
    -o -path '*/site-packages/gssapi/*.so' -o -path '*/site-packages/krb5/*.so' \))
  mkdir "${scratch}/debian"
  printf 'Source: altastor-backup-server\n\nPackage: altastor-backup-server\nArchitecture: any\n' > "${scratch}/debian/control"
  (cd "${scratch}" && dpkg-shlibdeps -O "${files[@]}" 2>"${scratch}/log") | sed -n 's/^shlibs:Depends=//p' | grep . \
    || { cat "${scratch}/log" >&2; die "dpkg-shlibdeps found no dependencies."; }
}

build_deb() {
  say "Package"
  local version root app doc depends size file release="${BUILD_DIR}/release"
  for file in web/index.html tools/bin/abr-vmdk-tool tools/lib/nbdkit-abr-plugin.so vhdx/bin/abr-vhdx-tool.exe \
      agent/abr-agent.msi librevddk/lib64/libvixDiskLib.so; do
    [[ -e "${OUT}/${file}" ]] || die "${OUT}/${file} is missing: run the steps before deb first."
  done
  version="$(package_version)"
  root="$(new_stage package)"
  app="${root}/opt/altastor-backup"
  doc="${root}/usr/share/doc/altastor-backup-server"
  mkdir -p "${app}/web/dist" "${doc}" "${root}/DEBIAN" "${release}"

  (cd "${REPO_ROOT}" && git ls-files -z python/srv python/cli python/requirements.txt | xargs -0 cp --parents -t "${app}")
  cp -r "${OUT}/web/." "${app}/web/dist/"
  install -D -m 0755 -t "${app}/tools/abr-vmdk-tool" "${OUT}/tools/bin/abr-vmdk-tool" "${OUT}/tools/bin/abr-vmdk-tool.sh"
  install -D -m 0644 -t "${app}/tools/nbdkit-abr-plugin" "${OUT}/tools/lib/nbdkit-abr-plugin.so"
  install -D -m 0644 -t "${app}/tools/abr-vhdx-tool/x64" "${OUT}/vhdx/bin/abr-vhdx-tool.exe"
  install -D -m 0644 -t "${app}/tools/abr-agent" "${OUT}/agent/abr-agent.msi"
  cp -a "${OUT}/librevddk" "${app}/tools/librevddk"
  install_python_modules "${app}/.venv"

  install -D -m 0755 "${REPO_ROOT}/packaging/abr" "${root}/usr/bin/abr"
  install -D -m 0644 -t "${root}/usr/lib/systemd/system" "${REPO_ROOT}"/packaging/units/*
  install -D -m 0644 "${REPO_ROOT}/packaging/tmpfiles.conf" "${root}/usr/lib/tmpfiles.d/altastor-backup-server.conf"

  install -m 0644 "${REPO_ROOT}/LICENSE" "${REPO_ROOT}/NOTICE" "${REPO_ROOT}/packaging/copyright" "${doc}/"
  cp -r "${OUT}/tools/share/doc/abr-disk-tools" "${doc}/abr-disk-tools"
  install -D -m 0644 -t "${doc}/abr-webui" "${WEBUI}/LICENSE" "${WEBUI}/NOTICE"
  gzip -9n -c "${REPO_ROOT}/CHANGELOG.md" > "${doc}/changelog.gz"

  depends="$(shared_library_packages "${root}")"
  size="$(du -sk "${root}" | cut -f1)"
  sed -e "s/@VERSION@/${version}/" -e "s/@SIZE@/${size}/" -e "s/@SHLIBS@/${depends}/" \
    "${REPO_ROOT}/packaging/control.in" > "${root}/DEBIAN/control"
  install -m 0755 "${REPO_ROOT}"/packaging/{postinst,prerm,postrm} "${root}/DEBIAN/"
  (cd "${root}" && find opt usr -type f -print0 | sort -z | xargs -0 md5sum) > "${root}/DEBIAN/md5sums"

  dpkg-deb --root-owner-group -Zxz --build "${root}" "${release}/sys-protect-server_amd64.deb"
  install -m 0755 "${REPO_ROOT}/packaging/install.sh" "${release}/install.sh"
  (cd "${release}" && sha256sum sys-protect-server_amd64.deb install.sh > SHA256SUMS)
  say "SYS-PROTECT ${version}: ${release}"
  ls -l "${release}"
}

steps=("$@")
[[ "${#steps[@]}" -gt 0 ]] || steps=(web tools vhdx agent librevddk deb)
mkdir -p "${OUT}"
for step in "${steps[@]}"; do
  case "${step}" in
    web|tools|vhdx|agent|librevddk|deb) "build_${step}" ;;
    *) die "Unknown step: ${step}" ;;
  esac
done
