#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Installs the SYS-PROTECT server on Debian 13, or updates it to the newest release:
#
#   wget -qO- https://github.com/syslink-it-systems/abr-core/releases/latest/download/install.sh | bash
#
# as root. It adds MongoDB's package repository, installs the server's package with everything it needs, and starts it.
# Run again, it updates the server; its settings, catalog and backups stay.
#
# SYSPROTECT_BASE_URL names another place that has sys-protect-server_amd64.deb and SHA256SUMS, for example the folder
# of one release, https://github.com/syslink-it-systems/abr-core/releases/download/v26.12.1, or a web server of your
# own.

set -euo pipefail

BASE_URL="${SYSPROTECT_BASE_URL:-https://github.com/syslink-it-systems/abr-core/releases/latest/download}"
PACKAGE_FILE=sys-protect-server_amd64.deb
PACKAGE=altastor-backup-server
CONF=/etc/altastor-backup/server.conf
MONGODB_SERIES=8.0
MONGODB_KEY_FINGERPRINT=4B0752C1BCA238C0B4EE14DC41DE058A4E7DCA05
MONGODB_KEYRING=/usr/share/keyrings/mongodb-server-8.0.gpg
MONGODB_LIST=/etc/apt/sources.list.d/mongodb-org-8.0.list
START_SECONDS=180
DEBIAN_SOURCES=/etc/apt/sources.list.d/sys-protect-debian.sources

WORK=""

say() { printf '\n==> %s\n' "$*"; }
warn() { printf 'Warning: %s\n' "$*" >&2; }
die() { printf '\nError: %s\n' "$*" >&2; exit 1; }

remove_downloads() {
  rm -f -- "${WORK}/debian.sources" "${WORK}/mongodb.asc" "${WORK}/mongodb.gpg" "${WORK}/SHA256SUMS" "${WORK}/${PACKAGE_FILE}"
  rmdir -- "${WORK}"
}

installed_version() {
  local state
  state="$(dpkg-query -W -f='${db:Status-Status} ${Version}' "${PACKAGE}" 2>/dev/null || true)"
  [[ "${state}" != "installed "* ]] || echo "${state#installed }"
}

port_owner() {
  ss -Hltnp "sport = :$1" 2>/dev/null | sed -n 's/.*users:(("\([^"]*\)".*/\1/p' | sort -u | paste -sd, -
}

check_machine() {
  [[ "${EUID}" -eq 0 ]] || die "Run this as root, for example after \"su -\"."
  [[ "$(uname -m)" == x86_64 ]] || die "The server needs a 64-bit PC (amd64); this is $(uname -m)."
  local ID="" VERSION_ID="" PRETTY_NAME=""
  # shellcheck source=/dev/null
  . /etc/os-release
  [[ "${ID}" == debian && "${VERSION_ID}" == 13 ]] || die "The server needs Debian 13; this is ${PRETTY_NAME:-unknown}."
  [[ -d /run/systemd/system ]] || die "The server needs systemd, which does not run here."
  grep -qw avx /proc/cpuinfo || die "This processor does not show AVX, which MongoDB needs. In a Hyper-V VM, shut the VM \
down and switch off its processor compatibility mode: Set-VMProcessor <VM> -CompatibilityForMigrationEnabled \$false"

  local memory_mib free_mib
  memory_mib=$(( $(awk '/^MemTotal:/ {print $2}' /proc/meminfo) / 1024 ))
  [[ "${memory_mib}" -ge 3500 ]] || warn "This machine has ${memory_mib} MiB of memory; 4 GiB or more are recommended."
  free_mib="$(df -Pm /var | awk 'NR == 2 {print $4}')"
  [[ "${free_mib}" -ge 5000 ]] || die "/var has ${free_mib} MiB free; the installation needs 5000 MiB, and the backups more."
}

check_ports() {
  # An installed server holds the ports itself.
  [[ -z "$(installed_version)" ]] || return 0
  local port owner
  for port in 443 80; do
    owner="$(port_owner "${port}")"
    [[ -z "${owner}" ]] || die "Port ${port} is in use by ${owner}. The server needs ports 443 and 80: stop ${owner} first."
  done
}

apt_get() {
  DEBIAN_FRONTEND=noninteractive apt-get -q -o DPkg::Lock::Timeout=300 "$@"
}

# A Debian installed from a DVD goes on asking for the disc, and "apt-get update" fails without it.
disable_disc_sources() {
  local file changed
  for file in /etc/apt/sources.list /etc/apt/sources.list.d/*.list; do
    if [[ -f "${file}" ]] && grep -Eq '^[[:space:]]*deb(-src)?[[:space:]]+(\[[^]]*\][[:space:]]+)?cdrom:' "${file}"; then
      sed -Ei 's/^[[:space:]]*deb(-src)?[[:space:]]+(\[[^]]*\][[:space:]]+)?cdrom:/# Switched off by the SYS-PROTECT installer: &/' "${file}"
      echo "Switched off the installation disc in ${file}."
    fi
  done
  for file in /etc/apt/sources.list.d/*.sources; do
    [[ -f "${file}" ]] || continue
    # Paragraph by paragraph: only the ones that name a disc
    changed="$(awk 'BEGIN {RS = ""; ORS = "\n\n"}
      /(^|\n)URIs:[ \t]*cdrom:/ && !/(^|\n)Enabled:[ \t]*no/ {gsub(/(^|\n)Enabled:[^\n]*/, ""); sub(/^\n/, ""); $0 = "Enabled: no\n" $0}
      {print}' "${file}")"
    if grep -q '^URIs:[[:space:]]*cdrom:' "${file}" && [[ "${changed}" != "$(cat "${file}")" ]]; then
      printf '%s\n' "${changed}" > "${file}"
      echo "Switched off the installation disc in ${file}."
    fi
  done
}

# Whether apt has read the packages of a Debian suite, from whatever mirror
has_debian_suite() {
  apt-cache policy | grep "o=Debian,.*n=$1,.*c=main" > /dev/null
}

# Whether a Debian mirror is set up for a suite
names_debian_suite() {
  apt-get indextargets --format '$(REPO_URI) $(RELEASE) $(COMPONENT)' 'Created-By: Packages' \
    | grep -E "/debian(-security)?/? $1 main\$" > /dev/null
}

debian_source() {
  printf 'Types: deb\nURIs: %s\nSuites: %s\nComponents: main\nSigned-By: /usr/share/keyrings/debian-archive-keyring.gpg\n\n' "$1" "$2"
}

# Debian's own servers, for a machine installed from a DVD without a network mirror
add_missing_debian_sources() {
  ! has_debian_suite trixie || return 0
  {
    echo "# Added by the SYS-PROTECT installer: this machine had no working network mirror of Debian."
    debian_source https://deb.debian.org/debian trixie
    names_debian_suite trixie-updates || debian_source https://deb.debian.org/debian trixie-updates
    names_debian_suite trixie-security || debian_source https://deb.debian.org/debian-security trixie-security
  } > "${WORK}/debian.sources"
  install -m 0644 "${WORK}/debian.sources" "${DEBIAN_SOURCES}"
  echo "Added Debian's servers in ${DEBIAN_SOURCES}, since no working network mirror was set up."
  apt_get update
  has_debian_suite trixie || die "Debian's packages could not be read from deb.debian.org. Check this machine's internet access and try again."
}

add_mongodb_repository() {
  local key="${WORK}/mongodb.asc" fingerprint
  wget -q -O "${key}" "https://pgp.mongodb.com/server-${MONGODB_SERIES}.asc" || die "MongoDB's signing key could not be downloaded."
  fingerprint="$(gpg --show-keys --with-colons "${key}" | awk -F: '$1 == "fpr" {print $10; exit}')"
  [[ "${fingerprint}" == "${MONGODB_KEY_FINGERPRINT}" ]] || die "MongoDB's signing key is not the expected one (${fingerprint})."
  gpg --dearmor < "${key}" > "${WORK}/mongodb.gpg"
  install -m 0644 "${WORK}/mongodb.gpg" "${MONGODB_KEYRING}"
  # The packages for Debian 12: the repository's Debian 13 has no server yet, and these run there.
  echo "deb [arch=amd64 signed-by=${MONGODB_KEYRING}] https://repo.mongodb.org/apt/debian bookworm/mongodb-org/${MONGODB_SERIES} main" \
    > "${MONGODB_LIST}"
}

download_package() {
  wget -q -O "${WORK}/SHA256SUMS" "${BASE_URL}/SHA256SUMS" || die "Could not download ${BASE_URL}/SHA256SUMS."
  wget -q -O "${WORK}/${PACKAGE_FILE}" "${BASE_URL}/${PACKAGE_FILE}" || die "Could not download ${BASE_URL}/${PACKAGE_FILE}."
  (cd "${WORK}" && grep " ${PACKAGE_FILE}\$" SHA256SUMS | sha256sum --check --quiet -) \
    || die "The downloaded package is damaged: its checksum is not the one in SHA256SUMS. Try again."
}

wait_for_server() {
  local waited=0
  until wget -q --no-check-certificate -O /dev/null --timeout=5 --tries=1 "https://127.0.0.1:$(server_port)/health"; do
    if [[ "${waited}" -ge "${START_SECONDS}" ]]; then
      journalctl -u altastor-backup-server --no-pager -n 30 >&2 || true
      die "The server did not start within ${START_SECONDS} seconds. Its last messages are above."
    fi
    sleep 3
    waited=$((waited + 3))
  done
}

setting() {
  sed -n "s/^$1=//p" "${CONF}" | tail -n 1
}

server_port() {
  local port
  port="$(setting ALTASTOR_BACKUP_PORT)"
  echo "${port:-443}"
}

server_url() {
  local address port
  address="$(ip -4 route get 192.0.2.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')"
  port="$(server_port)"
  [[ "${port}" == 443 ]] && port="" || port=":${port}"
  echo "https://${address:-$(hostname -f)}${port}"
}

main() {
  local before first=yes
  check_machine
  # Settings that a removed server left behind keep its users, and their passwords.
  [[ ! -e "${CONF}" ]] || first=no
  before="$(installed_version)"
  WORK="$(mktemp -d /var/tmp/sys-protect-install.XXXXXX)"
  chmod 0755 "${WORK}"
  trap remove_downloads EXIT

  say "Preparing this machine"
  disable_disc_sources
  apt_get update
  add_missing_debian_sources
  apt_get install -y --no-install-recommends ca-certificates gnupg iproute2 wget
  check_ports
  add_mongodb_repository

  say "Downloading SYS-PROTECT"
  download_package

  say "Installing SYS-PROTECT and what it needs"
  apt_get update
  # The database first, so that the server finds it running.
  apt_get install -y --no-install-recommends mongodb-org-server
  systemctl enable --quiet --now mongod.service
  # _apt, the account apt downloads with, reads the package here.
  chmod 0644 "${WORK}/${PACKAGE_FILE}"
  # Without what Debian only recommends, a graphical QEMU and printing among it, which triples the download.
  apt_get install -y --no-install-recommends --allow-downgrades "${WORK}/${PACKAGE_FILE}"
  systemctl enable --quiet --now smbd.service

  say "Starting the server"
  systemctl start altastor-backup-server.service
  wait_for_server

  echo
  echo "SYS-PROTECT $(installed_version) is running."
  echo
  echo "  Web console:  $(server_url)"
  [[ -z "${before}" ]] || echo "  Updated from: ${before}"
  if [[ "${first}" == yes ]]; then
    echo "  User:         $(setting ABR_BOOTSTRAP_ADMIN_USER)"
    echo "  Password:     $(setting ABR_BOOTSTRAP_ADMIN_PASSWORD)"
    echo
    echo "The browser warns about the certificate, which the server made itself. Change the password after signing in."
  else
    echo "  Sign in with the users and passwords this server had before."
  fi
}

# Everything is in functions, so that a download that breaks off runs nothing.
main "$@"
