#!/usr/bin/env bash
set -euo pipefail

[[ "$3" == v1.0.0 ]]
case "$2" in
  linux/amd64) machine=x86_64 ;;
  linux/arm64) machine=aarch64 ;;
  *) exit 1 ;;
esac
[[ "$(docker run --rm --platform "$2" "$1")" == "$machine" ]]
