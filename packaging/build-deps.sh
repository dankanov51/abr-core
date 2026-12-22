#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Installs what packaging/build-package.sh needs, on Debian 13 and as root: the compilers and libraries, and vcpkg,
# which builds the AWS SDK for the disk tools, in VCPKG_ROOT (default: ~/vcpkg).

set -euo pipefail

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
  autoconf automake build-essential ca-certificates cmake curl dpkg-dev git golang-go libtool ninja-build nodejs npm \
  perl pkg-config python3 python3-dev python3-venv tar unzip zip \
  g++-mingw-w64-ucrt64 msitools wixl \
  libc-ares-dev libcurl4-openssl-dev libkrb5-dev libnbd-dev libssl-dev libzstd-dev nbdkit nbdkit-plugin-dev zlib1g-dev

VCPKG_ROOT="${VCPKG_ROOT:-${HOME}/vcpkg}"
[[ -d "${VCPKG_ROOT}/.git" ]] || git clone --quiet https://github.com/microsoft/vcpkg.git "${VCPKG_ROOT}"
"${VCPKG_ROOT}/bootstrap-vcpkg.sh" -disableMetrics
