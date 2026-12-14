#!/bin/bash
# Andantino 0.2.0 Preview. Keep all work behind the final call for curl | bash.
base='https://github.com/sipyourdrink-ltd/andantino-community/releases/download/v0.2.0-preview.6'
image=Andantino-0.2.0-6-OCR-Offline-ULMO.dmg
dir=Andantino-R6-OCR
size1=1183408772
size2=1183408771
sha1=c00c197126a3c0961b5edfaaf4f199179e1941cbcc7ff75140e9af6488cd3878
sha2=424f174586ea706b702194ebd480897857937eee9a89767870b711bfb1940076
whole=4c9829f1b643ad27f2cae56081d5cfad6cfbbdc5b097529aaa79d2caaf7190df
system_apps=/Applications

stop() { printf 'Stopped. %s\n' "$1" >&2; exit 1; }

check_app() {
  local app
  for app in "$system_apps/Andantino.app" "$HOME/Applications/Andantino.app"; do
    if [[ -e "$app" || -L "$app" ]]; then stop "Andantino already exists. Nothing will be replaced."; fi
  done
}

free_space() {
  local free
  free=$(df -Pk "${2:-.}" | awk 'NR==2 {print $4}')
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

# Terminal downloads may lack quarantine. Preserve an existing marker or add
# one, then verify it before the image is mounted or the app is installed.
quarantine() {
  local value
  if ! value=$(xattr -p com.apple.quarantine "$1" 2>/dev/null); then
    value=$marker
    xattr -w com.apple.quarantine "$value" "$1" || stop "Could not set the download marker."
  fi
  [[ "$value" =~ ^008[13]\;[[:xdigit:]]+\;[^\;]+\;[[:xdigit:]-]+$ ]] || stop "Unrecognized download marker."
  [[ $(xattr -p com.apple.quarantine "$1") == "$value" ]] || stop "Could not verify the download marker."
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
      --progress-bar --output "$name" "$base/$name" || stop "Download interrupted. Run the same command again to resume."
  fi
  verify "$name" "$size" "$hash"
}

prepare_image() {
  local part limit saved needed=12582912
  if [[ -e "$image" || -L "$image" ]]; then
    verify "$image" "$((size1 + size2))" "$whole"
  else
    for part in "$image.part01" "$image.part02"; do
      if [[ -e "$part" || -L "$part" ]]; then
        safe_file "$part"
        saved=$(stat -f %z "$part")
        limit=$size1
        if [[ "$part" == "$image.part02" ]]; then limit=$size2; fi
        ((saved <= limit)) || stop "Unexpected part size."
        needed=$((needed - saved / 1024))
      fi
    done
    free_space "$needed"
    download "$image.part01" "$size1" "$sha1"
    download "$image.part02" "$size2" "$sha2"
    free_space 7864320
    tmp=$(mktemp ./assembling.XXXXXXXX)
    quarantine "$tmp"
    printf 'Joining the verified parts…\n'
    cat "$image.part01" "$image.part02" > "$tmp"
    verify "$tmp" "$((size1 + size2))" "$whole"
    mv -n "$tmp" "$image"
    [[ ! -e "$tmp" ]] || stop "An image already exists."
    tmp=
  fi
  quarantine "$image"
  hdiutil verify "$image" || stop "Disk image verification failed."
  printf 'Verified %s/%s\nSHA-256 %s\n' "$PWD" "$image" "$whole"
}

check_bundle() {
  local app=$1 info="$1/Contents/Info.plist" resources="$1/Contents/Resources"
  [[ -d "$app" && ! -L "$app" && -f "$info" &&
     $(plutil -extract CFBundleIdentifier raw -o - "$info") == com.sipyourdrink.andantino &&
     $(plutil -extract CFBundleShortVersionString raw -o - "$info") == 0.2.0 &&
     $(plutil -extract CFBundleVersion raw -o - "$info") == 6 &&
     $(plutil -extract CFBundleExecutable raw -o - "$info") == Andantino &&
     -x "$app/Contents/MacOS/Andantino" && -x "$app/Contents/Helpers/AndantinoOCR" &&
     -s "$resources/engine/kb_serve.py" && -s "$resources/runtime/python-bin" && -d "$resources/models" ]] ||
    stop "The app does not match the published Preview. Nothing installed."
  codesign --verify --deep --strict "$app" || stop "Signature verification failed. Nothing installed."
  local policy
  policy=$(spctl --status) && [[ "$policy" == 'assessments enabled' ]] ||
    stop "Cannot confirm Gatekeeper is enabled. Nothing installed."
  spctl --assess --type execute --verbose=2 "$app" ||
    stop "Gatekeeper did not accept Andantino. Nothing installed. The verified image is in Downloads. Keep macOS protections enabled."
}

install_app() {
  mountdir=$(mktemp -d "$PWD/.mount.XXXXXXXX")
  hdiutil attach -readonly -nobrowse -noautoopen -mountpoint "$mountdir" "$image" ||
    stop "macOS could not mount the verified image."
  attached=yes
  check_bundle "$mountdir/Andantino.app"
  check_app
  if [[ ! -e "$apps" && ! -L "$apps" ]]; then mkdir -m 700 "$apps"; fi
  [[ -d "$apps" && ! -L "$apps" && -w "$apps" ]] || stop "No writable Applications folder."
  free_space 5505024 "$apps"

  # Check the copy in a private directory on the destination volume before
  # moving it into place. Pass the parent to mv so it cannot nest in an app.
  stage=$(mktemp -d "$apps/.Andantino.XXXXXXXX")
  ditto "$mountdir/Andantino.app" "$stage/Andantino.app" || stop "Could not copy the app."
  quarantine "$stage/Andantino.app"
  check_bundle "$stage/Andantino.app"
  check_app
  mv -n "$stage/Andantino.app" "$apps/"
  [[ ! -e "$stage/Andantino.app" ]] || stop "Another copy appeared. Nothing replaced."
  printf 'Installed %s/Andantino.app. Open it in Finder.\n' "$apps"
}

cleanup() {
  set +e
  if [[ -n "$tmp" ]]; then rm -f "$tmp"; fi
  if [[ -n "$stage" ]]; then rm -rf "$stage"; fi
  if [[ "$attached" == yes ]]; then
    hdiutil detach "$mountdir" || printf 'Eject the Andantino disk image in Finder.\n' >&2
  fi
  if [[ -n "$mountdir" ]]; then rmdir "$mountdir" 2>/dev/null; fi
  rmdir .working
}

main() {
  set -euo pipefail
  umask 077
  export PATH=/usr/bin:/bin:/usr/sbin:/sbin LC_ALL=C
  unset CDPATH
  local version answer
  [[ $# == 0 && $EUID != 0 ]] || stop "Run the command as your own user in Terminal."
  [[ $(uname -s) == Darwin && $(uname -m) == arm64 ]] || stop "Use an Apple Silicon Mac and native Terminal."
  version=$(sw_vers -productVersion)
  if ! [[ ${version%%.*} =~ ^[0-9]+$ ]] || ((${version%%.*} < 15)); then stop "macOS 15 or later is required."; fi
  check_app
  apps=$system_apps
  if [[ ! -d "$apps" || -L "$apps" || ! -w "$apps" ]]; then apps="$HOME/Applications"; fi

  exec 3<>/dev/tty || stop "Run the command in Terminal."
  printf '%s\n' 'Andantino 0.2.0 Preview · 2.37 GB from GitHub · both models and offline OCR.' \
    'This ad hoc build is not notarized. Gatekeeper rejected it during testing.' \
    'If macOS blocks it, the installer keeps the verified image and stops.' >&3
  printf 'Download to ~/Downloads/%s and install in %s if accepted? [y/N] ' "$dir" "$apps" >&3
  read -r answer <&3 || exit 1
  [[ "$answer" == y || "$answer" == Y ]] || exit 0

  cd -P "$HOME/Downloads" || stop "Downloads folder unavailable."
  if [[ ! -e "$dir" && ! -L "$dir" ]]; then mkdir -m 700 "$dir"; fi
  [[ -d "$dir" && ! -L "$dir" && -O "$dir" && $(stat -f %Lp "$dir") == 700 ]] || stop "Expected a private download directory."
  cd -P "$dir"
  mkdir .working || stop "Another download may be running. Check the folder."
  tmp= stage= mountdir= attached=no
  trap cleanup EXIT
  trap 'exit 130' INT TERM HUP
  marker=$(printf '0081;%x;Andantino;%s' "$(date +%s)" "$(uuidgen)")
  prepare_image
  check_app
  install_app
}

# Bash must parse the closing brace before it can begin the installation.
{ main "$@" </dev/null; }
