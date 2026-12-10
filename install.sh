#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
#
# ThermalHub setup — installs and configures everything ThermalHub needs. Safe to re-run.
# Installed as:  sudo thermalhub-setup [options]
#
# Options
#   --nvidia-control      allow NVIDIA fan control (runs ThermalHub as root; NVIDIA requires it)
#   --no-nvidia-control   run as the unprivileged 'thermalhub' user again
#   --acpi-lax            add acpi_enforce_resources=lax to the kernel command line (some boards
#                         need it for motherboard fan control; takes effect after a reboot)
#   --no-openrgb          don't install or configure OpenRGB
#   --no-firewall         don't add a firewall rule
#   --network             phones and other PCs on your network can open the dashboard; turns on
#                         HTTPS with a self-signed certificate
#   --local               only this PC can open the dashboard (and Tailscale: tailscale serve)
#   --tls                 serve the dashboard over HTTPS with a self-signed certificate
#   --no-tls              back to plain HTTP
#   --fan-driver=NAME     build and install an out-of-tree fan driver with DKMS: nct6687d (Nuvoton
#                         NCT6687D, many MSI boards) or it87 (newer ITE chips). Kernel code from
#                         outside your distribution: read the warning it prints first
#   --remove-fan-driver   undo --fan-driver: remove the DKMS module and go back to the kernel's driver
#   --yes, -y             answer yes to questions
#   --link                only print the dashboard links (they contain the access token)
#   --package             (used by the .deb/.rpm/Arch package scripts) non-interactive; the
#                         optional parts (OpenRGB, NVIDIA, sensors-detect) are left for a later
#                         sudo thermalhub-setup
set -euo pipefail
[ "$EUID" -eq 0 ] || exec sudo -- "$0" "$@"

NVIDIA=0 ACPI_LAX=0 OPENRGB=1 FIREWALL=1 YES=0 POSTINST=0 LINK=0 TLS=0 NETWORK=0 FAN_DRIVER=""
for a in "$@"; do
  case "$a" in
    --nvidia-control) NVIDIA=1 ;;
    --no-nvidia-control) NVIDIA=-1 ;;
    --acpi-lax) ACPI_LAX=1 ;;
    --no-openrgb) OPENRGB=0 ;;
    --no-firewall) FIREWALL=0 ;;
    --yes|-y) YES=1 ;;
    --package) POSTINST=1 ;;
    --link) LINK=1 ;;
    --network) NETWORK=1 ;;
    --local) NETWORK=-1 ;;
    --tls) TLS=1 ;;
    --no-tls) TLS=-1 ;;
    --fan-driver=nct6687d|--fan-driver=it87) FAN_DRIVER="${a#*=}" ;;
    --remove-fan-driver) FAN_DRIVER=remove ;;
    -h|--help) sed -n '5,28p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $a (see --help)"; exit 2 ;;
  esac
done

SRC="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
APP=/opt/thermalhub
ETC=/etc/thermalhub
CONF=$ETC/config.json
STATE=/var/lib/thermalhub
MODS=/etc/modules-load.d/thermalhub.conf
SVC_USER=thermalhub
# MANAGED: the files were installed by a .deb/.rpm/Arch package, which owns them; only configure.
MANAGED=$POSTINST
{ command -v dpkg >/dev/null && dpkg -S "$APP/bin/thermalhub" >/dev/null 2>&1; } && MANAGED=1
{ command -v rpm >/dev/null && rpm -qf "$APP/bin/thermalhub" >/dev/null 2>&1; } && MANAGED=1
{ command -v pacman >/dev/null && pacman -Qo "$APP/bin/thermalhub" >/dev/null 2>&1; } && MANAGED=1
if [ "$MANAGED" = 1 ]; then UNIT_DIR=/usr/lib/systemd/system; RULES_DIR=/usr/lib/udev/rules.d
else UNIT_DIR=/etc/systemd/system; RULES_DIR=/etc/udev/rules.d; fi
DROPIN=/etc/systemd/system/thermalhub.service.d/nvidia-root.conf
USER_DESKTOP="${SUDO_USER:-}"
[ "$USER_DESKTOP" = "root" ] && USER_DESKTOP=""
WARN=()

if [ -t 1 ]; then B=$'\033[1m' G=$'\033[32m' Y=$'\033[33m' N=$'\033[0m'; else B="" G="" Y="" N=""; fi
step() { printf '\n%s==> %s%s\n' "$B" "$*" "$N"; }
ok()   { printf '  %s✓%s %s\n' "$G" "$N" "$*"; }
note() { printf '  · %s\n' "$*"; }
warn() { printf '  %s!%s %s\n' "$Y" "$N" "$*"; WARN+=("$*"); }

set_conf() {  # set_conf KEY VALUE (empty VALUE removes KEY); keeps the file's owner and mode
  python3 - "$CONF" "$1" "$2" <<'PY'
import json, sys
path, key, val = sys.argv[1:]
c = json.load(open(path))
c.pop(key, None) if not val else c.__setitem__(key, val)
open(path, "w").write(json.dumps(c, indent=2) + "\n")
PY
}
conf_bind() {  # 127.0.0.1 if only this PC can reach the dashboard, else what it listens on
  python3 -c "import ipaddress,json,sys; b=json.load(open(sys.argv[1])).get('bind','0.0.0.0'); print('127.0.0.1' if b=='localhost' or ipaddress.ip_address(b).is_loopback else b)" "$CONF" 2>/dev/null || echo 0.0.0.0
}
show_link() {
  local token ip port url
  token="$(python3 - "$CONF" "$STATE/settings.json" <<'PY'
import json, sys
cfg = json.load(open(sys.argv[1]))
try:
    cfg.update({k: v for k, v in json.load(open(sys.argv[2])).items() if k == "token"})
except Exception:
    pass
print(cfg["token"])
PY
)"
  port="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1])).get('port', 8420))" "$CONF")"
  scheme="$(python3 -c "import json,sys; c=json.load(open(sys.argv[1])); print('https' if c.get('tls_cert') and c.get('tls_key') else 'http')" "$CONF")"
  ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
  url="$scheme://${ip:-localhost}:$port/#token=$token"
  echo "  This PC:  $scheme://localhost:$port/#token=$token"
  if [ "$(conf_bind)" = 127.0.0.1 ]; then
    echo "  Phones and other PCs: not allowed (sudo thermalhub-setup --network, or Tailscale)"
    return
  fi
  echo "  Network:  $url"
  if command -v qrencode >/dev/null; then qrencode -t ansiutf8 "$url"; fi
}
if [ "$LINK" = 1 ]; then
  [ -f "$CONF" ] || { echo "ThermalHub is not set up yet: sudo thermalhub-setup"; exit 1; }
  show_link
  exit 0
fi
ask()  { [ "$YES" = 1 ] && return 0; [ "$POSTINST" = 1 ] && return 1; [ -t 0 ] || return 1; read -r -p "  $1 [y/N] " r; [[ "$r" =~ ^[Yy] ]]; }
persist_module() { touch "$MODS"; grep -qx "$1" "$MODS" || echo "$1" >> "$MODS"; }
pwm_chips() {  # hwmon chips (except NZXT, which liquidctl drives) that expose fan PWM controls
  for d in /sys/class/hwmon/hwmon*; do
    n=$(cat "$d/name" 2>/dev/null || true)
    case "$n" in nzxt*|"") continue ;; esac
    if ls "$d"/pwm[0-9]* >/dev/null 2>&1; then echo "$n"; fi  # not `&&`: under pipefail a chip without PWM would end the script
  done | sort -u
}

# Package manager abstraction (tarball installs only; packages declare their dependencies).
PM=""
for c in apt-get dnf zypper pacman; do command -v "$c" >/dev/null && { PM=$c; break; }; done
pm_install() {  # pm_install <apt names> <dnf names> <zypper names> <pacman names>
  case "$PM" in
    apt-get) DEBIAN_FRONTEND=noninteractive apt-get install -y -qq $1 >/dev/null ;;
    dnf)     dnf install -y -q $2 >/dev/null ;;
    zypper)  zypper --non-interactive -q install $3 >/dev/null ;;
    pacman)  pacman -S --needed --noconfirm $4 >/dev/null ;;
    *) return 1 ;;
  esac
}
pm_has() {  # can the distribution install this package?
  case "$PM" in
    apt-get) apt-cache show "$1" >/dev/null 2>&1 ;;
    dnf)     dnf -q info "$1" >/dev/null 2>&1 ;;
    zypper)  zypper -q info "$1" 2>/dev/null | grep -q "^Name" ;;
    pacman)  pacman -Si "$1" >/dev/null 2>&1 ;;
    *) return 1 ;;
  esac
}

# Out-of-tree fan drivers, pinned to a reviewed upstream commit (bump deliberately, never "latest").
FAN_DRV_MARK=$ETC/fan-driver   # "<dkms name> <version>" of the driver setup installed, for the undo
declare -A FAN_DRV_REPO=([nct6687d]=https://github.com/Fred78290/nct6687d [it87]=https://github.com/frankcrawford/it87)
declare -A FAN_DRV_REF=([nct6687d]=3e4861052c5d7931e66b6cb6a6484e733ff8a419 [it87]=e4acfda0b104f63d92868ec628775923b1ad9da8)
declare -A FAN_DRV_MOD=([nct6687d]=nct6687 [it87]=it87)
declare -A FAN_DRV_INTREE=([nct6687d]=nct6683 [it87]=it87)   # the kernel driver it replaces
fan_driver_warning() {
  note "$1 is a fan driver from outside the Linux kernel (${FAN_DRV_REPO[$1]}, GPL-2.0)."
  note "It is built from source on this PC with DKMS and rebuilt after every kernel update."
  note "It runs inside the kernel: a bug in it can freeze the PC. It writes to the fan controller"
  note "chip directly, so a wrong board match can set wrong fan speeds until the next reboot."
  note "Undo at any time: sudo thermalhub-setup --remove-fan-driver"
}
fan_driver_newer_kernels() {  # installed kernels with headers newer than the running one
  local k
  for k in $( (ls /lib/modules; uname -r) | sort -uV | sed -n "/^$(uname -r)\$/,\$p" | tail -n +2); do
    [ -d "/lib/modules/$k/build" ] && echo "$k"
  done
}
fan_driver_repair() {  # the driver setup installed is not loaded (e.g. a kernel it was not built for): build, load
  local name ver mod old log=/var/log/thermalhub-fan-driver.log
  [ -f "$FAN_DRV_MARK" ] || return 0
  read -r name ver < "$FAN_DRV_MARK"; mod=${FAN_DRV_MOD[$name]}; old=${FAN_DRV_INTREE[$name]}
  [ -d "/sys/module/$mod" ] && return 0
  step "Fan driver $name is not loaded: building it for kernel $(uname -r)"
  if ! dkms install -m "$name" -v "$ver" -k "$(uname -r)" >>"$log" 2>&1; then
    warn "building $name failed (log: $log). Install the kernel headers, then: sudo thermalhub-setup --fan-driver=$name"
    return 0
  fi
  [ "$old" != "$mod" ] && { sed -i "/^$old\$/d" "$MODS" 2>/dev/null || true; modprobe -q -r "$old" 2>/dev/null || true; }
  if modprobe "$mod" 2>>"$log"; then persist_module "$mod"; ok "loaded $mod"; else warn "$mod did not load (see: sudo dmesg | tail)"; fi
}
fan_driver_install() {  # fan_driver_install nct6687d|it87
  local name=$1 ref=${FAN_DRV_REF[$1]} mod=${FAN_DRV_MOD[$1]} old=${FAN_DRV_INTREE[$1]}
  local ver="th.${ref:0:12}" tmp log=/var/log/thermalhub-fan-driver.log
  step "Fan driver $name (DKMS)"
  case "$PM" in
    apt-get) pm_install "dkms git linux-headers-$(uname -r)" "" "" "" &&   # + the metapackage, so new kernels get headers
             { ! pm_has linux-headers-generic || pm_install linux-headers-generic "" "" "" || true; } ;;
    dnf)     pm_install "" "dkms git kernel-devel-$(uname -r)" "" "" ;;
    zypper)  pm_install "" "" "dkms git kernel-default-devel" "" ;;
    pacman)  pm_install "" "" "" "dkms git $(cat "/usr/lib/modules/$(uname -r)/pkgbase" 2>/dev/null || echo linux)-headers" ;;
    *) false ;;
  esac || { warn "could not install dkms, git and the kernel headers; install them, then run: sudo thermalhub-setup --fan-driver=$name"; return 1; }
  tmp="$(mktemp -d)"
  if ! { git clone -q "${FAN_DRV_REPO[$name]}" "$tmp/src" && git -C "$tmp/src" -c advice.detachedHead=false checkout -q "$ref" &&
         [ "$(git -C "$tmp/src" rev-parse HEAD)" = "$ref" ]; }; then
    rm -rf "$tmp"; warn "could not download $name at commit ${ref:0:12}"; return 1
  fi
  [ -f "$FAN_DRV_MARK" ] && fan_driver_remove quiet
  rm -rf "/usr/src/$name-$ver"; mkdir -p "/usr/src/$name-$ver"
  (cd "$tmp/src" && git archive HEAD) | tar -x -C "/usr/src/$name-$ver"; rm -rf "$tmp"
  echo "$ver" > "/usr/src/$name-$ver/VERSION"
  sed -i "s/^PACKAGE_VERSION=.*/PACKAGE_VERSION=\"$ver\"/" "/usr/src/$name-$ver/dkms.conf"
  if ! { dkms add -m "$name" -v "$ver" && dkms install -m "$name" -v "$ver"; } >"$log" 2>&1; then
    warn "building $name failed (log: $log, and /var/lib/dkms/$name/$ver/build/make.log); nothing was changed"
    dkms remove -m "$name" -v "$ver" --all >/dev/null 2>&1 || true; rm -rf "/usr/src/$name-$ver"
    return 1
  fi
  for k in $(fan_driver_newer_kernels); do   # already installed, waiting for the next boot
    dkms install -m "$name" -v "$ver" -k "$k" >>"$log" 2>&1 || warn "building $name for kernel $k failed (log: $log)"
  done
  mkdir -p "$ETC"; echo "$name $ver" > "$FAN_DRV_MARK"
  ok "built and installed $name (commit ${ref:0:12}); it is rebuilt after kernel updates"
  if [ "$old" != "$mod" ]; then echo "blacklist $old" > "/etc/modprobe.d/thermalhub-$name.conf"; sed -i "/^$old\$/d" "$MODS" 2>/dev/null || true; fi
  systemctl stop thermalhub 2>/dev/null || true   # fans go back to the BIOS while the driver changes
  modprobe -q -r "$old" 2>/dev/null || true
  if modprobe "$mod" 2>>"$log"; then
    persist_module "$mod"; ok "loaded $mod (also at every boot)"
  elif mokutil --sb-state 2>/dev/null | grep -qi enabled; then
    persist_module "$mod"
    warn "Secure Boot is on and refused the new driver. Enrol the DKMS key once: sudo mokutil --import /var/lib/shim-signed/mok/MOK.der (choose a password), reboot, pick Enroll MOK, enter the password"
  else
    fan_driver_remove quiet
    warn "$mod did not load on this board (see: sudo dmesg | tail), so it was removed again and $old is back"
  fi
}
fan_driver_remove() {  # back to the kernel's own driver
  local name ver
  [ -f "$FAN_DRV_MARK" ] || { [ "${1:-}" = quiet ] || ok "no fan driver was installed by ThermalHub"; return 0; }
  read -r name ver < "$FAN_DRV_MARK"
  [ "${1:-}" = quiet ] || step "Removing fan driver $name"
  modprobe -q -r "${FAN_DRV_MOD[$name]}" 2>/dev/null || true
  dkms remove -m "$name" -v "$ver" --all >/dev/null 2>&1 || true
  rm -rf "/usr/src/$name-$ver" "/etc/modprobe.d/thermalhub-$name.conf" "$FAN_DRV_MARK"
  sed -i "/^${FAN_DRV_MOD[$name]}\$/d" "$MODS" 2>/dev/null || true
  modprobe -q "${FAN_DRV_INTREE[$name]}" 2>/dev/null && persist_module "${FAN_DRV_INTREE[$name]}" || true
  [ "${1:-}" = quiet ] || ok "removed $name; the kernel's ${FAN_DRV_INTREE[$name]} driver is back"
}

# --------------------------------------------------------------------------- stop while we work
for s in thermalhub nzxt-bridge; do
  if systemctl is-active --quiet "$s" 2>/dev/null; then
    step "Stopping $s (fans are handed back to the BIOS meanwhile)"
    systemctl stop "$s" && ok "stopped"
  fi
done

# --------------------------------------------------------------------------- packages
if [ "$MANAGED" = 0 ]; then
  step "Packages"
  [ -n "$PM" ] || { echo "No supported package manager (apt, dnf, zypper, pacman) found."; exit 1; }
  [ "$PM" = apt-get ] && { apt-get update -qq || warn "apt-get update failed; using cached package lists"; }
  if pm_install "python3-venv acl lm-sensors qrencode" "python3 acl lm_sensors qrencode" \
                "python3 acl sensors qrencode" "python acl lm_sensors qrencode"; then
    ok "python, acl, lm-sensors, qrencode ($PM)"
  else
    warn "some packages failed to install via $PM; continuing"
  fi
fi

# --------------------------------------------------------------------------- service user + files
step "Service user and files"
if ! id "$SVC_USER" >/dev/null 2>&1; then
  if getent group "$SVC_USER" >/dev/null; then useradd --system --no-create-home --shell /usr/sbin/nologin -g "$SVC_USER" "$SVC_USER"
  else useradd --system --no-create-home --shell /usr/sbin/nologin --user-group "$SVC_USER"; fi
fi
ok "user '$SVC_USER'"
if [ "$MANAGED" = 0 ]; then
  install -d "$APP/lib" "$APP/bin" "$APP/libexec"
  rm -rf "$APP/lib/thermalhub" && cp -r "$SRC/src/thermalhub" "$APP/lib/thermalhub"
  find "$APP/lib" -name __pycache__ -prune -exec rm -rf {} +
  install -m 0755 "$SRC/packaging/bin/thermalhub" "$APP/bin/thermalhub"
  install -m 0755 "$SRC/packaging/helpers/hwmon-perms.sh" "$APP/libexec/hwmon-perms.sh"
  install -m 0755 "$SRC/packaging/helpers/openrgb-detectors.py" "$APP/libexec/openrgb-detectors.py"
  if [ "$SRC" != "$APP/setup" ]; then   # keep a copy of the installer for thermalhub-setup
    rm -rf "$APP/setup.new"; install -d "$APP/setup.new"
    cp -r "$SRC/install.sh" "$SRC/uninstall.sh" "$SRC/src" "$SRC/packaging" "$APP/setup.new/"
    [ -d "$SRC/wheelhouse" ] && cp -r "$SRC/wheelhouse" "$APP/setup.new/"
    rm -rf "$APP/setup" && mv "$APP/setup.new" "$APP/setup"
  fi
  ln -sf "$APP/bin/thermalhub" /usr/local/bin/thermalhub
  ln -sf "$APP/setup/install.sh" /usr/local/sbin/thermalhub-setup
fi
[ -x "$APP/venv/bin/python" ] || python3 -m venv "$APP/venv"
REQS=("liquidctl==1.16.0" "openrgb-python==0.3.8" "nvidia-ml-py==13.615.71" "paho-mqtt==2.2.0")
WHEELS=""; for w in "$SRC/wheelhouse" "$APP/setup/wheelhouse" "$APP/wheelhouse"; do [ -d "$w" ] && { WHEELS=$w; break; }; done
if [ -n "$WHEELS" ] && "$APP/venv/bin/pip" install -q --no-index --find-links "$WHEELS" "${REQS[@]}" 2>/dev/null; then
  ok "Python dependencies installed offline"
else
  "$APP/venv/bin/pip" install -q --disable-pip-version-check "${REQS[@]}"
  ok "Python dependencies installed from PyPI"
fi
ok "ThermalHub $("$APP/bin/thermalhub" --version 2>/dev/null | awk '{print $2}') in $APP — commands: thermalhub, thermalhub-setup"

# --------------------------------------------------------------------------- configuration (+ migration)
step "Configuration"
install -d -m 0750 -o root -g "$SVC_USER" "$ETC"
if [ ! -f "$CONF" ] && [ -f /etc/nzxt-bridge/config.json ]; then
  sed 's#/var/lib/nzxt-bridge#/var/lib/thermalhub#g' /etc/nzxt-bridge/config.json > "$CONF"
  ok "migrated settings from nzxt-bridge (same token)"
fi
if [ ! -f "$CONF" ]; then
  if [ "$NETWORK" = 0 ] && [ "$POSTINST" = 0 ] && [ "$YES" = 0 ] && [ -t 0 ]; then
    note "Who may open the dashboard?"
    echo "    1) Only this PC (with Tailscale, also your devices anywhere: sudo tailscale serve --bg 8420)"
    echo "    2) Phones and other PCs on this network, over HTTPS (browsers warn once per device)"
    read -r -p "  Choose [1/2, default 1] " r
    if [ "$r" = 2 ]; then NETWORK=1; else NETWORK=-1; fi
  fi
  BIND=127.0.0.1; [ "$NETWORK" = 1 ] && BIND=0.0.0.0  # unasked (package, --yes): this PC only
  TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  printf '{\n  "config_version": 1,\n  "bind": "%s",\n  "port": 8420,\n  "token": "%s"\n}\n' "$BIND" "$TOKEN" > "$CONF"
  ok "created $CONF"
else
  ok "kept $CONF"
fi
chown root:"$SVC_USER" "$CONF" && chmod 0640 "$CONF"
if [ "$NETWORK" = 1 ]; then
  [ "$(conf_bind)" = 127.0.0.1 ] && set_conf bind 0.0.0.0
  [ "$TLS" = 0 ] && TLS=1  # the token must not cross the network in the clear
elif [ "$NETWORK" = -1 ]; then
  set_conf bind 127.0.0.1
fi
if [ "$(conf_bind)" = 127.0.0.1 ]; then ok "dashboard on this PC only (phones and other PCs: sudo thermalhub-setup --network)"
elif [ "$TLS" = 1 ] || { [ "$TLS" = 0 ] && python3 -c "import json,sys; c=json.load(open(sys.argv[1])); sys.exit(0 if c.get('tls_cert') and c.get('tls_key') else 1)" "$CONF"; }; then
  ok "dashboard open to your network, over HTTPS"
else warn "the dashboard is open to your network over plain HTTP, so its token crosses the network unencrypted: sudo thermalhub-setup --network turns on HTTPS, --local keeps it on this PC"; fi
install -d -m 0750 -o "$SVC_USER" -g "$SVC_USER" "$STATE"
if [ -d /var/lib/nzxt-bridge ] && [ ! -f "$STATE/state.json" ]; then
  cp -a /var/lib/nzxt-bridge/. "$STATE/" && chown -R "$SVC_USER:$SVC_USER" "$STATE"
  ok "migrated fan settings, presets and dashboard settings"
fi
PORT="$(python3 -c "import json; print(json.load(open('$CONF')).get('port', 8420))")"

# --------------------------------------------------------------------------- remove nzxt-bridge (pre-1.0 name)
if [ -e /etc/systemd/system/nzxt-bridge.service ] || [ -d /opt/nzxt-bridge ]; then
  step "Removing the old nzxt-bridge install"
  systemctl disable --now nzxt-bridge.service >/dev/null 2>&1 || true
  rm -rf /etc/systemd/system/nzxt-bridge.service /etc/systemd/system/nzxt-bridge.service.d /opt/nzxt-bridge
  rm -f /usr/lib/systemd/system-sleep/nzxt-bridge /usr/local/sbin/nzxt-bridge-setup /etc/modules-load.d/nzxt-bridge.conf \
        /etc/udev/rules.d/70-nzxt-bridge.rules /etc/udev/rules.d/71-nzxt-bridge-hwmon.rules /etc/udev/rules.d/99-nzxt-bridge-acl.rules
  id nzxt >/dev/null 2>&1 && userdel nzxt 2>/dev/null || true
  getent group nzxt >/dev/null && groupdel nzxt 2>/dev/null || true
  ok "removed (settings were carried over; /etc/nzxt-bridge and /var/lib/nzxt-bridge kept as backup)"
fi

# --------------------------------------------------------------------------- fan controller driver
if [ "$FAN_DRIVER" = remove ]; then fan_driver_remove
elif [ -n "$FAN_DRIVER" ]; then
  step "Out-of-tree fan driver"; fan_driver_warning "$FAN_DRIVER"
  if [ "$YES" = 1 ] || { [ -t 0 ] && read -r -p "  Build and install $FAN_DRIVER? [y/N] " r && [[ "$r" =~ ^[Yy] ]]; }; then
    fan_driver_install "$FAN_DRIVER" || true
  else note "skipped"; fi
fi

step "Motherboard fan controller"
modprobe -q coretemp 2>/dev/null || true; modprobe -q k10temp 2>/dev/null || true
fan_driver_repair
CHIPS="$(pwm_chips)"
if [ -z "$CHIPS" ]; then
  # Super I/O drivers only probe their own I/O ports and refuse to load if the chip isn't there,
  # so trying them is safe. sensors-detect (which also probes SMBus) is the last resort.
  for m in nct6775 nct6683 it87 f71882fg w83627ehf; do
    grep -qsx "blacklist $m" /etc/modprobe.d/thermalhub-*.conf && continue   # replaced by the fan driver setup installed
    if modprobe -q "$m" 2>/dev/null; then
      sleep 1
      if [ -n "$(pwm_chips)" ]; then persist_module "$m"; ok "loaded $m (also at every boot)"; break; fi
      modprobe -q -r "$m" 2>/dev/null || true
    fi
  done
  if [ -z "$(pwm_chips)" ] && [ "$POSTINST" = 0 ] && command -v sensors-detect >/dev/null; then
    note "no Super I/O driver matched; running sensors-detect --auto"
    OUT="$(sensors-detect --auto 2>&1 < /dev/null || true)"
    for m in $(printf '%s\n' "$OUT" | sed -n '/#----cut here----/,/#----cut here----/p' | grep -vE '^#|^$' | awk '{print $1}'); do
      modprobe -q "$m" 2>/dev/null && persist_module "$m" && ok "loaded $m (also at every boot)"
    done
  fi
  CHIPS="$(pwm_chips)"
fi
if [ -n "$CHIPS" ]; then
  ok "fan controls found: $(echo $CHIPS | tr ' ' ',')"
  if printf '%s\n' "$CHIPS" | grep -qx nct6687 && [ ! -d /sys/module/nct6687 ]; then
    warn "nct6687 (Nuvoton NCT6687D, common on MSI boards): the kernel's nct6683 driver shows its fans read-only. For control: sudo thermalhub-setup --fan-driver=nct6687d"
  fi
elif dmesg 2>/dev/null | grep -qiE "(nct6775|it87|nct6683).*(ACPI|resource|busy)|ACPI.*conflict.*(0x2e|0x4e|0x290|0x295)"; then
  if [ "$ACPI_LAX" = 1 ]; then
    if command -v grubby >/dev/null; then
      grubby --update-kernel=ALL --args="acpi_enforce_resources=lax" && ok "added acpi_enforce_resources=lax — reboot, then run: sudo thermalhub-setup"
    elif [ -f /etc/default/grub ] && ! grep -q "acpi_enforce_resources=lax" /etc/default/grub; then
      sed -i 's/^GRUB_CMDLINE_LINUX_DEFAULT="\(.*\)"/GRUB_CMDLINE_LINUX_DEFAULT="\1 acpi_enforce_resources=lax"/' /etc/default/grub
      if command -v update-grub >/dev/null; then update-grub >/dev/null 2>&1; else grub-mkconfig -o /boot/grub/grub.cfg >/dev/null 2>&1; fi
      ok "added acpi_enforce_resources=lax — reboot, then run: sudo thermalhub-setup"
    else
      warn "could not find a supported boot loader configuration to add acpi_enforce_resources=lax"
    fi
  else
    warn "the firmware (ACPI) reserves the fan controller. Fix: sudo thermalhub-setup --acpi-lax, then reboot"
  fi
elif [ "$POSTINST" = 1 ]; then
  warn "no motherboard fan controls found yet — run: sudo thermalhub-setup (it can also run sensors-detect)"
else
  if printf '%s\n' "${OUT:-}" | grep -q 'ITE IT8'; then
    warn "an ITE fan controller was found but no kernel driver supports it. For control: sudo thermalhub-setup --fan-driver=it87"
  else
    warn "no motherboard fan controls found (the board may need a newer kernel, or an out-of-tree driver: sudo thermalhub-setup --fan-driver=it87 for newer ITE chips, --fan-driver=nct6687d for MSI boards with an NCT6687D)"
  fi
fi

# --------------------------------------------------------------------------- udev rules + permissions
step "Device permissions"
if [ "$MANAGED" = 0 ]; then
  for r in 70-thermalhub.rules 71-thermalhub-hwmon.rules 99-thermalhub-acl.rules; do
    install -D -m 0644 "$SRC/packaging/udev/$r" "$RULES_DIR/$r"
  done
  install -D -m 0755 "$SRC/packaging/systemd/thermalhub.sleep" /usr/lib/systemd/system-sleep/thermalhub
fi
udevadm control --reload 2>/dev/null || true   # no udevd in containers/chroots
udevadm trigger --subsystem-match=hidraw --subsystem-match=usb --action=change 2>/dev/null || true
udevadm settle 2>/dev/null || true
for h in /sys/class/hwmon/hwmon*; do "$APP/libexec/hwmon-perms.sh" "$h"; done
for d in /sys/class/hidraw/hidraw*; do grep -qi ":00001E71:" "$d/device/uevent" 2>/dev/null && setfacl -m "g:$SVC_USER:rw" "/dev/$(basename "$d")" || true; done
ok "USB (NZXT), fan PWM and suspend/resume"

# --------------------------------------------------------------------------- OpenRGB
if [ "$OPENRGB" = 1 ] && [ "$POSTINST" = 1 ]; then
  note "OpenRGB is set up by: sudo thermalhub-setup (it needs your desktop user)"
elif [ "$OPENRGB" = 1 ]; then
  step "OpenRGB"
  ORGB=""
  if command -v openrgb >/dev/null; then ORGB="$(command -v openrgb)"; ok "already installed: $ORGB"
  elif pm_has openrgb; then
    pm_install openrgb openrgb openrgb openrgb && ORGB="$(command -v openrgb)" && ok "installed from your distribution"
  elif command -v flatpak >/dev/null; then
    if flatpak info --system org.openrgb.OpenRGB >/dev/null 2>&1; then
      ORGB="flatpak run org.openrgb.OpenRGB"; ok "already installed from Flathub"
    else
      note "not in your distribution's repositories; installing from Flathub"
      flatpak install -y --noninteractive --system flathub org.openrgb.OpenRGB >/dev/null 2>&1 \
        && ORGB="flatpak run org.openrgb.OpenRGB" && ok "installed from Flathub"
    fi
    # The Flatpak ships no udev rules; since 1.0 OpenRGB prints the rules for its own version
    # (https://openrgb.org/udev). Without them it cannot open USB RGB devices, and some of its
    # detectors then crash it.
    RULES_TMP="$(mktemp)"
    if flatpak run org.openrgb.OpenRGB --print-udev-rules > "$RULES_TMP" 2>/dev/null && grep -q 'OpenRGB udev rules' "$RULES_TMP"; then
      install -D -m 0644 "$RULES_TMP" /etc/udev/rules.d/60-openrgb.rules && udevadm control --reload && udevadm trigger && ok "OpenRGB device rules"
    else
      warn "OpenRGB did not print its udev rules; some RGB devices may be inaccessible (see https://openrgb.org/udev)"
    fi
    rm -f "$RULES_TMP"
  fi
  if [ -z "$ORGB" ]; then
    warn "could not install OpenRGB automatically — get it from https://openrgb.org, then run: sudo thermalhub-setup"
  else
    modprobe -q i2c-dev 2>/dev/null && persist_module i2c-dev   # RAM / motherboard RGB live on SMBus
    if [ -n "$USER_DESKTOP" ]; then
      UHOME="$(getent passwd "$USER_DESKTOP" | cut -d: -f6)"; UID_D="$(id -u "$USER_DESKTOP")"
      UNIT_USER="$UHOME/.config/systemd/user"
      sudo -u "$USER_DESKTOP" mkdir -p "$UNIT_USER/default.target.wants"
      cat > "$UNIT_USER/openrgb-server.service" <<UNIT
[Unit]
Description=OpenRGB SDK server (used by ThermalHub)
# Give up after repeated crashes instead of restarting OpenRGB forever.
StartLimitIntervalSec=120
StartLimitBurst=5

[Service]
ExecStart=$ORGB --server --server-port 6742 --noautoconnect
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
UNIT
      chown "$USER_DESKTOP": "$UNIT_USER/openrgb-server.service"
      sudo -u "$USER_DESKTOP" ln -sf ../openrgb-server.service "$UNIT_USER/default.target.wants/openrgb-server.service"
      UCTL=(sudo -u "$USER_DESKTOP" XDG_RUNTIME_DIR="/run/user/$UID_D" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$UID_D/bus" systemctl --user)
      if "${UCTL[@]}" daemon-reload 2>/dev/null; then
        "${UCTL[@]}" restart openrgb-server.service 2>/dev/null || true
        # OpenRGB writes its detector list on first start; switch every NZXT detector off so it never
        # touches devices liquidctl already drives (two programs on one controller collide).
        case "$ORGB" in
          flatpak*) OCONF="$UHOME/.var/app/org.openrgb.OpenRGB/config/OpenRGB/OpenRGB.json" ;;
          *)        OCONF="$UHOME/.config/OpenRGB/OpenRGB.json" ;;
        esac
        for _ in $(seq 1 20); do [ -s "$OCONF" ] && grep -q '"detectors"' "$OCONF" && break; sleep 1; done
        if [ -s "$OCONF" ] && python3 "$APP/libexec/openrgb-detectors.py" "$OCONF" NZXT; then
          chown "$USER_DESKTOP": "$OCONF"
          "${UCTL[@]}" restart openrgb-server.service 2>/dev/null || true
          ok "OpenRGB server runs at login for $USER_DESKTOP; NZXT detectors disabled"
        else
          warn "OpenRGB runs, but its NZXT detectors could not be switched off: disable them in OpenRGB → Settings → Supported Devices"
        fi
      else
        ok "OpenRGB server will start at your next login ($USER_DESKTOP)"
        warn "log out and back in once, then run: sudo thermalhub-setup (switches off OpenRGB's NZXT detectors)"
      fi
    else
      warn "run this with sudo from your desktop user so OpenRGB can be set up for you"
    fi
  fi
fi

# --------------------------------------------------------------------------- firewall
if [ "$FIREWALL" = 1 ] && [ "$(conf_bind)" = 127.0.0.1 ]; then
  step "Firewall"
  ok "dashboard on this PC only; no rule needed"
elif [ "$FIREWALL" = 1 ]; then
  step "Firewall"
  DEV="$(ip -o -4 route show default 2>/dev/null | awk '{print $5; exit}' || true)"
  CIDR="$(ip -o -4 addr show dev "$DEV" 2>/dev/null | awk '{print $4; exit}' || true)"
  NET="$(python3 -c "import ipaddress,sys; print(ipaddress.ip_interface(sys.argv[1]).network)" "$CIDR" 2>/dev/null || true)"
  if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
    [ -n "$NET" ] && ufw allow from "$NET" to any port "$PORT" proto tcp comment thermalhub >/dev/null && ok "ufw: allowed $NET → port $PORT"
    ip link show tailscale0 >/dev/null 2>&1 && ufw allow in on tailscale0 to any port "$PORT" proto tcp comment thermalhub >/dev/null && ok "ufw: allowed Tailscale"
  elif command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
    [ -n "$NET" ] && firewall-cmd -q --permanent --add-rich-rule="rule family=ipv4 source address=$NET port port=$PORT protocol=tcp accept" && firewall-cmd -q --reload && ok "firewalld: allowed $NET → port $PORT"
  else
    ok "no active firewall; nothing to do"
  fi
fi

# --------------------------------------------------------------------------- NVIDIA
if command -v nvidia-smi >/dev/null || [ -e /proc/driver/nvidia ]; then
  step "NVIDIA"
  if [ "$NVIDIA" = 0 ] && [ ! -f "$DROPIN" ] && [ "$POSTINST" = 0 ] && [ -t 0 ] && [ "$YES" = 0 ]; then
    note "NVIDIA only allows fan control to root. Allowing it runs ThermalHub as root (less isolation)."
    if ask "Allow NVIDIA fan control?"; then NVIDIA=1; else NVIDIA=-1; fi
  fi
  if [ "$NVIDIA" = 1 ] || { [ "$NVIDIA" = 0 ] && [ -f "$DROPIN" ]; }; then
    # NVML checks CAP_SYS_ADMIN, which the unit's empty CapabilityBoundingSet takes even from root.
    install -d "$(dirname "$DROPIN")"
    printf '[Service]\nUser=root\nGroup=root\nCapabilityBoundingSet=CAP_SYS_ADMIN\n' > "$DROPIN"
    ok "ThermalHub runs as root: NVIDIA fans controllable"
  elif [ "$NVIDIA" = -1 ]; then
    rm -f "$DROPIN"; ok "NVIDIA fans read-only (ThermalHub runs as '$SVC_USER')"
  else ok "NVIDIA fans read-only (enable: sudo thermalhub-setup --nvidia-control)"; fi
fi

# --------------------------------------------------------------------------- HTTPS
if [ "$TLS" = 1 ]; then
  step "HTTPS"
  if ! command -v openssl >/dev/null; then warn "openssl is missing, so no certificate could be made; install it and run: sudo thermalhub-setup --tls"
  else
    if [ ! -s "$ETC/tls.crt" ] || [ ! -s "$ETC/tls.key" ]; then
      SAN="DNS:$(hostname),DNS:localhost,IP:127.0.0.1"
      ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"  # the address the dashboard link uses, not every bridge
      [ -n "$ip" ] && SAN="$SAN,IP:$ip"
      openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 825 \
        -subj "/CN=$(hostname)" -addext "subjectAltName=$SAN" -keyout "$ETC/tls.key" -out "$ETC/tls.crt" 2>/dev/null
      chown root:"$SVC_USER" "$ETC/tls.key" "$ETC/tls.crt"; chmod 0640 "$ETC/tls.key"; chmod 0644 "$ETC/tls.crt"
      ok "self-signed certificate for $(hostname), valid 825 days: $ETC/tls.crt"
    fi
    set_conf tls_cert "$ETC/tls.crt"; set_conf tls_key "$ETC/tls.key"
    ok "dashboard served over HTTPS (browsers warn once per device about the self-signed certificate)"
  fi
elif [ "$TLS" = -1 ]; then
  step "HTTPS"
  set_conf tls_cert ""; set_conf tls_key ""
  ok "dashboard served over plain HTTP (the certificate in $ETC is kept)"
fi

# --------------------------------------------------------------------------- conflicting tools
step "Other fan tools"
RIVALS=()
for s in coolercontrold fancontrol thinkfan nbfc_service; do systemctl is-active --quiet "$s" 2>/dev/null && RIVALS+=("$s"); done
if [ ${#RIVALS[@]} -eq 0 ]; then ok "none running"
else
  for s in "${RIVALS[@]}"; do
    if ask "$s also controls fans and will fight ThermalHub. Stop and disable it?"; then systemctl disable --now "$s" >/dev/null 2>&1 && ok "disabled $s"
    else warn "$s is running and will fight ThermalHub for the fans"; fi
  done
fi

# --------------------------------------------------------------------------- service
step "Service"
[ "$MANAGED" = 0 ] && install -D -m 0644 "$SRC/packaging/systemd/thermalhub.service" "$UNIT_DIR/thermalhub.service"
systemctl daemon-reload 2>/dev/null || true
systemctl enable thermalhub.service >/dev/null 2>&1 || true
RUNAS=$SVC_USER; [ -f "$DROPIN" ] && RUNAS=root
if ! CHECK="$(sudo -u "$RUNAS" "$APP/bin/thermalhub" --config "$CONF" --check-config 2>&1)"; then
  # A running service keeps its old config; a stopped one leaves the fans with the BIOS.
  warn "not (re)started, the config is broken: $CHECK. Fix $CONF, then: sudo systemctl restart thermalhub"
else
  systemctl restart thermalhub.service || true
  sleep 3
  if systemctl is-active --quiet thermalhub; then ok "running"; else warn "service failed to start: journalctl -u thermalhub -b"; fi
fi

# --------------------------------------------------------------------------- summary
step "Check"
timeout 60 sudo -u "$RUNAS" "$APP/bin/thermalhub" --config "$CONF" --diagnose 2>&1 | sed 's/^/  /' || true

echo
echo "${B}ThermalHub is installed.${N}"
# The links carry the access token: print them only to a terminal, never into a package-manager
# log (apt's term.log, pacman.log) or a file the output is piped to.
if [ -t 1 ]; then show_link
else echo "  Dashboard link (contains the access token, so not written to logs): sudo thermalhub-setup --link"; fi
if [ ${#WARN[@]} -gt 0 ]; then
  printf '\n%sNeeds attention:%s\n' "$Y" "$N"; for w in "${WARN[@]}"; do echo "  - $w"; done
fi
echo
if [ "$POSTINST" = 1 ]; then echo "Finish the optional parts (network access, OpenRGB, NVIDIA, sensors-detect): sudo thermalhub-setup"
else echo "Re-run any time: sudo thermalhub-setup   (checks and repairs everything)"; fi
[ "$(conf_bind)" = 127.0.0.1 ] && echo "Phones and other PCs: sudo thermalhub-setup --network (HTTPS), or Tailscale"
