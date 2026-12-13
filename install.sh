#!/bin/bash
# Andantino Preview 0.2.0 (6). Download and verify the offline image.
# Run a browser-saved copy with /bin/bash. Never pipe a download to a shell.
set -euo pipefail
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin LC_ALL=C
unset CDPATH
base='https://github.com/sipyourdrink-ltd/andantino-community/releases/download/v0.2.0-preview.6'
image=Andantino-0.2.0-6-OCR-Offline-ULMO.dmg
size1=1183408772
size2=1183408771
sha1=c00c197126a3c0961b5edfaaf4f199179e1941cbcc7ff75140e9af6488cd3878
sha2=424f174586ea706b702194ebd480897857937eee9a89767870b711bfb1940076
whole=4c9829f1b643ad27f2cae56081d5cfad6cfbbdc5b097529aaa79d2caaf7190df
guide=https://getandantino.com/#quick-install
stop() { printf 'Stopped. %s\nManual Finder guide: %s\n' "$1" "$guide" >&2; exit 1; }
check_app() {
  local app
  for app in /Applications/Andantino.app "$HOME/Applications/Andantino.app"; do
    if [[ -e "$app" || -L "$app" ]]; then stop "Andantino is already installed. Nothing will be replaced."; fi
  done
}
free_space() {
  local free
  free=$(df -Pk . | awk 'NR==2 {print $4}')
  if ! [[ "$free" =~ ^[0-9]+$ ]] || ((free < $1)); then stop "Not enough free space. Allow 12 GiB before downloading."; fi
}
safe_file() {
  [[ ! -L "$1" && -f "$1" && -O "$1" && $(stat -f %l "$1") == 1 ]] || stop "Unexpected file in the download folder."
}
verify() {
  safe_file "$1"
  [[ $(stat -f %z "$1") == "$2" ]] || stop "Wrong size for $1. Move it aside before retrying."
  printf 'Checking SHA-256 for %s\n' "$1"
  printf '%s  %s\n' "$3" "$1" | shasum -a 256 -c - || stop "Hash mismatch. Do not open this file. Move it aside before retrying."
}
origin() {
  xattr -p com.apple.quarantine "$1" 2>/dev/null || stop "No browser download marker. Use the manual Finder guide."
}
download() {
  local name="$1" size="$2" hash="$3" have=0
  if [[ -e "$name" || -L "$name" ]]; then
    safe_file "$name"
    have=$(stat -f %z "$name")
  fi
  if ((have < size)); then
    printf 'Downloading %s (%s of %s bytes already saved)\n' "$name" "$have" "$size"
    curl -q --fail --location --proto '=https' --proto-redir '=https' --connect-timeout 25 \
      --speed-limit 1024 --speed-time 60 --max-filesize "$size" --continue-at - \
      --progress-bar --output "$name" "$base/$name" || stop "Download interrupted. Run this same script again to resume."
  fi
  verify "$name" "$size" "$hash"
}
[[ $# == 0 && $EUID != 0 && -t 0 && -t 1 ]] || stop "Run the saved script as your user in Terminal."
[[ $(uname -s) == Darwin && $(uname -m) == arm64 ]] || stop "Use an Apple Silicon Mac and native Terminal."
version=$(sw_vers -productVersion)
if ! [[ ${version%%.*} =~ ^[0-9]+$ ]] || ((${version%%.*} < 15)); then stop "macOS 15 or later is required."; fi
check_app
[[ -f "$0" && ! -L "$0" ]] || stop "Save the helper in your browser first."
marker=$(origin "$0")
[[ "$marker" =~ ^008[13]\;[[:xdigit:]]+\;[^\;]+\;[[:xdigit:]-]+$ ]] || stop "Unrecognized download marker. Keep macOS protections enabled."
printf '%s\n' 'Andantino 0.2.0 Preview · 2.37 GB from GitHub · includes both models and offline OCR.' \
  'Ad hoc signature, no Apple notarization. macOS may block this Preview.' \
  'This helper only downloads, verifies and offers to open the disk image.' \
  'It leaves your apps, documents and MCP settings alone.'
read -r -p 'Download to ~/Downloads/Andantino-R6-OCR? [y/N] ' answer || exit 1
[[ "$answer" == y || "$answer" == Y ]] || exit 0
cd -P "$HOME/Downloads" || stop "Downloads folder unavailable."
dir=Andantino-R6-OCR
if [[ ! -e "$dir" && ! -L "$dir" ]]; then mkdir -m 700 "$dir"; fi
[[ -d "$dir" && ! -L "$dir" && -O "$dir" && $(stat -f %Lp "$dir") == 700 ]] || stop "Expected a private download directory."
cd -P "$dir"
mkdir .working || stop "Another download may be running. Check the folder."
trap 'rmdir .working' EXIT
trap 'exit 130' INT TERM HUP
if [[ ! -e "$image" && ! -L "$image" ]]; then
  needed=12582912
  for part in "$image.part01" "$image.part02"; do
    if [[ -e "$part" || -L "$part" ]]; then
      safe_file "$part"
      saved=$(stat -f %z "$part")
      ((saved <= size1)) || stop "Unexpected part size."
      needed=$((needed - saved / 1024))
    fi
  done
  free_space "$needed"
  download "$image.part01" "$size1" "$sha1"
  download "$image.part02" "$size2" "$sha2"
  free_space 7864320
  tmp=$(mktemp ./assembling.XXXXXXXX)
  xattr -w com.apple.quarantine "$marker" "$tmp" || stop "Unable to preserve the download marker."
  printf 'Joining the verified parts…\n'
  cat "$image.part01" "$image.part02" > "$tmp"
  verify "$tmp" "$((size1 + size2))" "$whole"
  mv -n "$tmp" "$image"
  [[ ! -e "$tmp" ]] || stop "An image already exists."
else
  verify "$image" "$((size1 + size2))" "$whole"
fi
[[ "$(origin "$image")" == "$marker" ]] || stop "Download marker mismatch. Do not open the image."
hdiutil verify "$image" || stop "Disk image verification failed."
check_app
printf 'Verified %s/%s\nSHA-256 %s\n' "$PWD" "$image" "$whole"
read -r -p 'Open the verified disk image in Finder? [y/N] ' answer || exit 1
[[ "$answer" == y || "$answer" == Y ]] || exit 0
check_app
open "$PWD/$image" || stop "macOS could not open the disk image."
printf '%s\n' 'Drag Andantino to Applications in Finder. Do not replace an existing copy.' \
  'Stop on a macOS block, signature error, damage or malware warning.'
