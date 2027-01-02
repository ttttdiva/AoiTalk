#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd -P -- "$(dirname "$0")" && pwd -P)"
PROJECT_DIR="$(cd -P -- "$SCRIPT_DIR/.." && pwd -P)"
if [[ -n "${RELEASE_TARGET:-}" && "${RELEASE_TARGET}" != "main" ]]; then
  echo "[ERROR] RELEASE_TARGET must remain main for the fixed origin/main release."
  exit 1
fi
RELEASE_TARGET="main"
PUBLISH_ONLY=0
if [[ "${1:-}" == "--publish-only" || "${1:-}" == "-PublishOnly" ]]; then
  PUBLISH_ONLY=1
  shift
fi
if [[ -n "${EXPO_PUBLIC_AOITALK_READ_ONLY_DIAGNOSTICS:-}" && "${AOITALK_MOBILE_QA_BUILD:-}" != "1" ]]; then
  echo "[ERROR] EXPO_PUBLIC_AOITALK_READ_ONLY_DIAGNOSTICS is a QA-only read-only diagnostics variant and must be unset for release builds."
  exit 1
fi
if [[ -n "${AOITALK_MOBILE_QA_BUILD:-}" ]]; then
  if [[ "$AOITALK_MOBILE_QA_BUILD" != "1" || "${AOITALK_BUILD_ONLY:-}" != "1" || "$PUBLISH_ONLY" == "1" ]]; then
    echo "[ERROR] QA branch-build requires explicit build-only mode and cannot publish."
    exit 1
  fi
fi
# Artifact location: artifacts/releases/mobile/vVERSION/aoitalk-mobile.apk
# The signing credential is Windows CurrentUser DPAPI. Both entrypoints
# must use the very same detached snapshot and transactional artifact copy.
# No command here signs an APK from a mutable launch checkout.
if ! command -v cygpath >/dev/null 2>&1 || ! command -v powershell.exe >/dev/null 2>&1; then
  echo "[ERROR] AoiTalk release signing requires the configured Windows account and Git Bash."
  exit 1
fi
if (( PUBLISH_ONLY )); then
  set -- -PublishOnly "$@"
fi
exec powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass \
  -File "$(cygpath -aw "$SCRIPT_DIR/build_mobile_apk.ps1")" \
  -ProjectRoot "$(cygpath -aw "$PROJECT_DIR")" "$@"
