#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_SHARE="${HOME}/.local/share/izbornik"
BIN_DIR="${HOME}/.local/bin"
APPS_DIR="${HOME}/.local/share/applications"
ICONS_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"

mkdir -p "${APP_SHARE}" "${BIN_DIR}" "${APPS_DIR}" "${ICONS_DIR}"
rm -rf "${APP_SHARE}/izbornik" "${APP_SHARE}/assets"
cp -r "${ROOT_DIR}/izbornik" "${ROOT_DIR}/assets" "${APP_SHARE}/"
cp "${ROOT_DIR}/packaging/izbornik" "${BIN_DIR}/izbornik"
chmod +x "${BIN_DIR}/izbornik"
cp "${ROOT_DIR}/assets/izbornik.svg" "${ICONS_DIR}/izbornik.svg"

sed "s|^Exec=.*|Exec=${BIN_DIR}/izbornik|" \
  "${ROOT_DIR}/packaging/izbornik.desktop" > "${APPS_DIR}/izbornik.desktop"

echo "[OK] Изборник установлен в ${BIN_DIR}/izbornik"
echo "     Ярлык: ${APPS_DIR}/izbornik.desktop"
