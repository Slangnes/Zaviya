#!/bin/bash
# Zaviya 1.5 hotfix for the AYN Thor: less heat and power use in games.
# What it brings has not been measured on a Thor yet; --report records it.
#
# In Konsole (Desktop Mode) or over SSH, with no game running:
#   bash v1.5-thor-heat.sh             install, then restart the Thor once
#   bash v1.5-thor-heat.sh --status    which of the fixed files are active
#   bash v1.5-thor-heat.sh --report    record heat, clocks and power for 20
#                                      minutes while you play (--report 40: 40)
#   bash v1.5-thor-heat.sh --undo      back to the released files, then restart
#
# The released files stay as they are on disk. Fixed copies are bind-mounted
# over them at boot, the way test boot images do it (initramfs, /hotfix), so
# official updates still install, and the next one removes this hotfix.
#
# Not in it, because they need a new image: 60 Hz and a frame limit as the
# default (set both in Quick Access > Performance) and the kernel's command line.
#
# --bundle FILE, in a checkout, writes a copy of this script that carries the
# fixed files itself. Without them it downloads them from the commit below.
set -euo pipefail

# The commit that has the fixed files. It is older than the one adding this script.
COMMIT=${THOR_HEAT_COMMIT:-389237150bcbf8745764253799115fdd7ba9d1ab}
URL=https://raw.githubusercontent.com/Slangnes/Zaviya/$COMMIT
# part | path in the repository | sha256 as released in v1.5 | sha256 of the fixed file
FILES=${THOR_HEAT_FILES:-'
heat|sm8650-overlay/usr/lib/konkr/konkrd|59c9c4ccc71c8aaa0c80f1f00e19db83f282b22e0fc78caf2c4434d36f0fb573|a8e78e971375e4b158460d189b41a997fd6ff6e5d079e8cfad670e0c5b874893
heat|steamos-overlay/usr/lib/steamos-arm/power_limits.py|8edf10cda5f9cbdf444e63e267f22a5c42c1b361a4e31fe107918f9acdf2231f|cf3b165650f11efb8359696ea0479dccf33e71aba87a71645d8b4e6889b7e74b
bottom|dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/thor-backlightd|5e8c982fbca40e6390e00bfd07d35d0476cda0b9911cc5cbf2d0f139c0e93cb3|b184444e923784c5d2fdd85d57ae05659d20773d4038b01e0522d16556eddd50
bottom|dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/dashboard|b5faf2fbece3bebc3427ddd0afadb0e56ce5666a1cdcea73b53dc768d6371d69|9e975e31a6ca6e4e1b102150df222cf6db36d8698184349cab683162d268eaba
bottom|dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/qml/DashPage.qml|9b1e3fcbf9ce104b5a0e620d79030e89469bac6b5b4e38d4b73eccef3d1d038f|fa132fad7d316140b1ad2627ca007f2be44824075159216d3483e0ff519f5b6f
bottom|dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/qml/HomePage.qml|b7ab2201dede7030c2c883b671296ce2655ce634b31befe7051bf8cb13e3e9c8|a58861b7a0cbc49f20a87413a33951afc2482b356c0ef131bb3a07f8bee98dbb
bottom|dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/qml/Keyboard.qml|6b8325f3f4a0edc7b6476d8a20d5fd57cad357aa54689aa9c866960e37108e1a|ae3c53f9f87e3e34cc88b6228b4938979f34b9b2a7fc325bc67cd5301174549c
bottom|dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/qml/Main.qml|47aef9d26e450fa3cd5eebc42d425e0444dbfe646ffb3c7daf112883b51184c2|73960d94c479ce6bbab3282b644a8f6f356e3582746e04f667ba906f0105b4a3
bottom|dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/qml/NotesPage.qml|21ecefee2be1dd3b5c118afdba84bfd7b1fc5c05a91ad39df2a1e934fb4d08a5|7729c46c983603c5a6bcdd37219ed2f67692f845d4e4dd53ec2bd82aa6377a6c
bottom|dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/qml/SettingsPage.qml|dd0f2aa9e31b2078a3ea7dedb39fcb125be7d93c09cba00b64a569669efd2b45|b922a2301f58ee5a5392a8f6ebf23119df668869e64f122afc184f1cf1ae302b
bottom|dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/qml/SkinsPage.qml|269eff3fa2de2d5c14d32cc1fc27176b19876c399908d7bf77c14a9a76a06d31|ef08ca37d6885a37bdb1fb01097ec7d53079d8e84ff04ac6ed749c42f408e792
bottom|sm8650-overlay/usr/lib/konkr/konkr-sleep|ab5cee97b5bccfa647cf663f10021f716c40e9eb282fd6077884c97d1358c781|7d5a0cd7da6fe5b44377d96cb3ada7d39ca3e1663bdfa5343ba0580712fc1c48
sound|steamos-overlay/usr/lib/steamos/sm8550-audio-pipewire|af87ad7556906847d85bd4564071440fc93b7e3235459b917a5d7a098bd0c845|b476b1e5e4b6367df524cf5806228e6d76928d271310824483e8fcba2cdbbd90
loadout|external-and-mods/Decky/common/loadout/main.py|ccb3379cd39864fa02c76db7426e50fd621db6e6958505d3a388cf93430d38d3|a62521217a172a761be2b7f91815c81daba505114032b45848c20da31b92aa9d
'}
PARTS=(heat bottom sound loadout)      # without "heat" there is nothing to install

R=${THOR_HEAT_ROOT:-}                  # the tests use a fake root
KEEP=/var/lib/steamos-arm/thor-heat
UNIT=thor-heat-hotfix.service
UNITS=/usr/lib/systemd/system
PLUGIN=/home/steamos/homebrew/plugins/loadout/main.py

die() { echo "$*" >&2; exit 1; }
sha() { sha256sum "$1" 2>/dev/null | cut -d' ' -f1; }
rows() { grep "^$1|" <<<"$FILES"; }

target() {                             # where a file of the repository is on the device
  if [[ $1 == */Decky/common/loadout/main.py ]]; then echo "$PLUGIN"; else echo "/${1#*/}"; fi
}

check_device() {
  local compat
  compat=$(tr '\0' '\n' <"$R/sys/firmware/devicetree/base/compatible") || compat=
  grep -qx 'ayn,thor' <<<"$compat" || die "This hotfix is only for the AYN Thor."
  [[ ! -e $R/var/lib/konkr-update/pending ]] \
    || die "An official update is waiting for a restart. Restart the Thor first: it may already have these changes."
}

check_no_game() {
  [[ -n $FORCE || ! -e $R/run/konkr/game.json ]] && return
  grep -Eq '"appid": 0\b' "$R/run/konkr/game.json" || die "Close the game first. If none is running, add --force."
}

restart_services() {
  local u failed=0
  # power_limits.py is read by konkrd and steamos-arm-power, only at their start.
  for u in konkrd steamos-arm-power thor-backlightd; do
    # A crash loop uses up systemd's five starts in ten seconds, and the next
    # start would be refused.
    systemctl reset-failed "$u.service" 2>/dev/null || true
    systemctl restart "$u.service" || failed=1
  done
  return "$failed"
}

pids() { systemctl show -p MainPID --value konkrd.service thor-backlightd.service | xargs; }

healthy() {                            # a crash loop changes the PID every two seconds
  local a b
  sleep "${THOR_HEAT_WAIT:-3}"; a=$(pids)
  sleep "${THOR_HEAT_WAIT:-6}"; b=$(pids)
  [[ $a =~ ^[1-9][0-9]*\ [1-9][0-9]*$ && $a == "$b" ]]
}

# Loadout's panel lives in the home folder, where nothing can be mounted over it
# without blocking its removal in Decky. Replace the file, if it is this one.
swap_plugin() {                        # <what it has to be now> <what it becomes>
  if cmp -s "$1" "$R$PLUGIN"; then cat "$2" >"$R$PLUGIN"; fi            # keeps owner and mode
}

remove_files() {
  if [[ -e $R$UNITS/$UNIT && -e $R$KEEP/loadout.fixed ]]; then          # no unit: an update has been here
    swap_plugin "$R$KEEP/loadout.fixed" "$R$KEEP/loadout.released"
  fi
  systemctl stop "$UNIT" 2>/dev/null || true          # unmounts the copies
  rm -f "$R$UNITS/multi-user.target.wants/$UNIT" "$R$UNITS/$UNIT"
  systemctl daemon-reload
  rm -rf "$R$KEEP"
  restart_services || echo "A service did not start again: restart the Thor." >&2
}

undo() {
  [[ -e $R$UNITS/$UNIT || -e $R$KEEP ]] || { echo "The hotfix is not installed."; return; }
  remove_files
  echo "The hotfix is removed and the released files are active again. Restart the Thor once."
}

write_unit() {                         # <file with "sha256  path" of each file to cover>
  local dst
  cat <<UNIT
[Unit]
Description=Zaviya v1.5 hotfix: less heat on the AYN Thor
# Mounts fixed copies over the released files. The next official update removes
# this unit; to undo it before that, run the hotfix script with --undo.
DefaultDependencies=no
RequiresMountsFor=$KEEP
After=local-fs.target
Before=konkrd.service steamos-arm-power.service thor-backlightd.service display-manager.service
Conflicts=shutdown.target
Before=shutdown.target
ConditionFirmware=device-tree-compatible(ayn,thor)

[Service]
Type=oneshot
RemainAfterExit=yes
# Only over exactly the files the copies were made from.
ExecCondition=/usr/bin/sha256sum --check --status $KEEP/released.sha256
UNIT
  while read -r _ dst; do
    echo "ExecStart=/usr/bin/mount --bind $KEEP/files$dst $dst"
    echo "ExecStopPost=-/usr/bin/umount --lazy $dst"
  done <"$1"
  printf '\n[Install]\nWantedBy=multi-user.target\n'
}

# The fixed files, laid out like the repository, checked against the table.
fetch() {                              # <folder>
  local part path new f
  if grep -q '^__FILES__$' "$0"; then
    # -m: a new date, or Python might go on with what it kept of an older copy
    sed '1,/^__FILES__$/d' "$0" | base64 -d | tar -xzm -C "$1"
  fi
  while IFS='|' read -r part path _ new; do
    f=$1/$path; mkdir -p "${f%/*}"
    if [[ -n $FROM ]]; then cp "$FROM/$path" "$f"
    elif [[ ! -e $f ]]; then curl -fsSL --retry 3 -o "$f" "$URL/$path"; fi
    [[ $(sha "$f") == "$new" ]] || die "$path: damaged or a different version. Nothing was changed."
    case $(head -n1 "$f") in
      *python*) python3 -c 'import ast, sys; ast.parse(open(sys.argv[1], encoding="utf-8").read())' "$f" ;;
      *bash) bash -n "$f" ;;
    esac
  done < <(rows '[a-z]*')
}

as_released() {                        # <part>: are all its files the ones from v1.5?
  local path old
  while IFS='|' read -r _ path old _; do
    [[ $(sha "$R$(target "$path")") == "$old" ]] || return 1
  done < <(rows "$1")
}

install_hotfix() {
  local part path old new dst
  mkdir -p "$R${KEEP%/*}"
  TMP=$(mktemp -d "$R$KEEP.XXXXXX"); trap 'rm -rf "$TMP"' EXIT
  chmod 0755 "$TMP"
  mkdir "$TMP/new" "$TMP/files"
  fetch "$TMP/new"
  if [[ -e $R$UNITS/$UNIT || -e $R$KEEP ]]; then echo "Replacing the hotfix that is installed."; remove_files; fi
  for part in "${PARTS[@]}"; do
    if ! as_released "$part"; then
      [[ $part != heat ]] || die "This Thor's fan and clock service (konkrd) is not the one from release 1.5, so the hotfix does not fit. It is not installed."
      echo "Leaving out the part \"$part\": its files are not the ones from release 1.5."
      continue
    fi
    while IFS='|' read -r _ path old new; do
      dst=$(target "$path")
      if [[ $part == loadout ]]; then
        cp "$R$dst" "$TMP/loadout.released"; cp "$TMP/new/$path" "$TMP/loadout.fixed"
        continue
      fi
      mkdir -p "$TMP/files${dst%/*}"
      mv "$TMP/new/$path" "$TMP/files$dst"
      chmod --reference="$R$dst" "$TMP/files$dst"
      echo "$old  $dst" >>"$TMP/released.sha256"
    done < <(rows "$part")
  done
  rm -rf "$TMP/new"
  write_unit "$TMP/released.sha256" >"$TMP/$UNIT"
  mv "$TMP" "$R$KEEP"
  install -D -m0644 "$R$KEEP/$UNIT" "$R$UNITS/$UNIT"
  mkdir -p "$R$UNITS/multi-user.target.wants"
  ln -sfn "../$UNIT" "$R$UNITS/multi-user.target.wants/$UNIT"
  [[ ! -e $R$KEEP/loadout.fixed ]] || swap_plugin "$R$KEEP/loadout.released" "$R$KEEP/loadout.fixed"
  sync
  systemctl daemon-reload
  if systemctl start "$UNIT" && systemctl is-active --quiet "$UNIT" && restart_services && healthy; then
    cat <<EOF

Done. Now
 1. Restart the Thor once.
 2. In a game, open Quick Access > Performance. Set the refresh rate to 60 Hz
    and the frame limit to 60 or 30. That should save the most, and this hotfix
    cannot do it for you.
Undo: bash $0 --undo
EOF
  else
    echo "The fixed files do not run on this system. Going back to the released ones." >&2
    remove_files; exit 1
  fi
}

status() {
  local part path old new now
  while IFS='|' read -r part path old new; do
    now=$(sha "$R$(target "$path")")
    case $now in "$new") now=fixed ;; "$old") now=released ;; '') now=missing ;; *) now=other ;; esac
    printf '%-9s %-8s %s\n' "$now" "$part" "$(target "$path")"
  done < <(rows '[a-z]*')
  echo "hotfix service: $(systemctl is-active "$UNIT" || true)"
}

recorder() {
  cat <<'PY'
import collections
import glob
import json
import os
import subprocess
import sys
import time

MINUTES, OUT, STATE, R = float(sys.argv[1]), *sys.argv[2:5]       # R: a fake root in tests
STEP = float(os.environ.get("THOR_HEAT_STEP", 5))
GPU = "/sys/class/devfreq/3d00000.gpu"
HZ = os.sysconf("SC_CLK_TCK")


def rd(path):
    try:
        with open(R + path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip("\0\n ")
    except OSError:
        return ""


def num(path, scale=1.0):
    try:
        return float(rd(path)) / scale
    except ValueError:
        return None


def find(pattern, name, value):
    hits = sorted(p[len(R):] for p in glob.glob(R + pattern))
    return next((p for p in hits if rd(f"{p}/{name}") == value), "")


ZONES = [(p[len(R):], rd(p[len(R):] + "/type")) for p in glob.glob(R + "/sys/class/thermal/thermal_zone*")]
FAN = find("/sys/class/hwmon/hwmon*", "name", "pwmfan")
BATTERY = find("/sys/class/power_supply/*", "type", "Battery")
CPUS = [(p[len(R):], rd(p[len(R):] + "/related_cpus")) for p in sorted(glob.glob(R + "/sys/devices/system/cpu/cpufreq/policy*"))]


def battery():
    """Watts out of the battery, or into it on the charger, which heats the Thor too."""
    now, amps, volts = (num(f"{BATTERY}/{n}_now", 1e6) for n in ("power", "current", "voltage"))
    watts = abs(now) if now else abs(amps * volts) if amps and volts else None
    return {"battery W" if rd(BATTERY + "/status") == "Discharging" else "into battery W": watts}


def sample():
    s = {}
    for side in ("cpu", "gpu"):
        temps = [t for p, kind in ZONES if side in kind and (t := num(p + "/temp", 1000)) is not None and 0 < t < 150]
        if temps:
            s[f"{side.upper()} °C"] = max(temps)
    s["fan %"] = num(FAN + "/pwm1", 2.55) if FAN else None
    s.update(battery())
    for p, cores in CPUS:
        name = "CPU " + "-".join(dict.fromkeys((cores.split() or ["?"])[i] for i in (0, -1))) + " GHz"
        s[name], s[name + ", limit"] = num(p + "/scaling_cur_freq", 1e6), num(p + "/scaling_max_freq", 1e6)
    s["GPU MHz"], s["GPU MHz, limit"] = num(GPU + "/cur_freq", 1e6), num(GPU + "/max_freq", 1e6)
    return {k: v for k, v in s.items() if v is not None}


def cpu_times():
    """CPU seconds of each process, the idle and total time of all cores, and
    how many processes were ever started."""
    procs, total, idle, started = {}, 0, 0, 0
    for path in glob.glob(R + "/proc/[0-9]*/stat"):
        text = rd(path[len(R):])
        if ")" in text:
            head, tail = text.rsplit(")", 1)
            f = tail.split()
            procs[path] = (head.split("(", 1)[1].split("/")[0], (int(f[11]) + int(f[12])) / HZ)
    for line in rd("/proc/stat").splitlines():
        f = line.split()
        if f[0] == "cpu":
            total, idle = sum(map(int, f[1:9])), int(f[4]) + int(f[5])
        elif f[0] == "processes":
            started = int(f[1])
    return procs, total, idle, started


def display():
    """What Steam asked gamescope for, whether it limits the game (1) and the screen's rate."""
    names = ("GAMESCOPE_FPS_LIMIT", "GAMESCOPE_DYNAMIC_REFRESH", "GAMESCOPE_LIMITER_FEEDBACK",
             "GAMESCOPE_DISPLAY_REFRESH_RATE_FEEDBACK")
    try:
        out = subprocess.run(["runuser", "-u", "steamos", "--", "env", "DISPLAY=:0", "xprop", "-root", *names],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return ", ".join(line.replace("GAMESCOPE_", "").replace("(CARDINAL)", "") for line in out.splitlines() if " = " in line)


class Stretch:
    """The time one game ran with one performance profile."""

    def __init__(self):
        self.values, self.procs, self.display = collections.defaultdict(list), collections.Counter(), ""
        self.secs = self.busy = self.started = 0.0

    def text(self, title):
        out = [f"{title}, {self.secs / 60:.1f} min", f"  {'':22}{'average':>9}{'lowest':>9}{'highest':>9}"]
        for k, v in self.values.items():
            digits = 2 if "GHz" in k else 0 if "MHz" in k else 1
            out.append(f"  {k:22}" + "".join(f"{x:9.{digits}f}" for x in (sum(v) / len(v), min(v), max(v))))
        if self.secs:
            out.append(f"  {'all cores busy %':22}{100 * self.busy / self.secs:9.1f}")
            out.append(f"  {'processes started/min':22}{60 * self.started / self.secs:9.0f}")
            top = [f"{n} {100 * t / self.secs:.1f}%" for n, t in self.procs.most_common(12) if t]
            out.append("  busiest, % of one core: " + ", ".join(top))
        return "\n".join(out + [f"  display: {self.display}"])


def journal():
    try:
        out = subprocess.run(["journalctl", "-u", "konkrd", "-b", "-o", "short", "--no-pager", "-n", "400"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    lines = [line.split(None, 3) for line in out.splitlines()]          # month, day, time, host konkrd[1]: text
    told = [(f[2], f[3].split(": ", 1)[-1]) for f in lines if len(f) == 4]
    return "\n".join(f"  {at} {text}" for at, text in told if text.startswith(("heat:", "fan:", "profile")))[-6000:]


def closed(since):
    """The games closed meanwhile, from the bottom screen's play log."""
    try:
        log = json.loads(rd("/home/steamos/.local/state/steamos-arm/sessions.json"))
        return [f"game {e['appid']} closed after {e['minutes']} min, {e['fps']} fps on average" for e in log if e["end"] >= since]
    except (ValueError, KeyError, TypeError):
        return []


def write(stretches, begin):
    boot = " ".join(w for w in rd("/proc/cmdline").split() if not w.startswith(("root=", "androidboot.", "serial")))
    parts = [f"Thor heat report, {time.strftime('%Y-%m-%d %H:%M', time.localtime(begin))}, {STATE} the hotfix",
             f"kernel {rd('/proc/sys/kernel/osrelease')}: {boot}"]
    parts += [s.text(", ".join(key)) for key, s in stretches.items()] + closed(begin)
    parts += ["konkrd on heat and fan:\n" + journal()]
    with open(OUT + ".tmp", "w", encoding="utf-8") as fh:
        fh.write("\n\n".join(parts))
    if os.geteuid() == 0 and not R:
        os.chown(OUT + ".tmp", 1000, 1000)
    os.replace(OUT + ".tmp", OUT)


def main():
    stretches, begin, end = {}, time.time(), time.monotonic() + 60 * MINUTES
    before, last, written = cpu_times(), time.monotonic(), 0.0
    while last < end:
        time.sleep(STEP)
        try:
            game = json.loads(rd("/run/konkr/game.json") or "{}")
        except ValueError:
            game = {}
        try:
            profile = json.loads(rd("/var/lib/konkrd/state.json") or "{}").get("profile", "?")
        except ValueError:
            profile = "?"
        name = f"game {game['appid']}" if game.get("appid") else "no game"
        s = stretches.setdefault((name, profile), Stretch())
        for k, v in sample().items():
            s.values[k].append(v)
        now, after = time.monotonic(), cpu_times()
        s.secs += now - last
        for path, (comm, t) in after[0].items():
            s.procs[comm] += max(0.0, t - before[0].get(path, (comm, 0.0))[1])
        total = after[1] - before[1]
        s.busy += (now - last) * (1 - (after[2] - before[2]) / total) if total else 0
        s.started += after[3] - before[3]
        before, last = after, now
        if now - written >= min(60, 12 * STEP):
            s.display = display()
            write(stretches, begin)
            written = now
    write(stretches, begin)


main()
PY
}

# Runs on its own, also while you switch to Game Mode. The report has the app
# ids of the games and the names of the programs that ran, nothing else about you.
report() {                             # <minutes>
  local state=before out
  [[ $(systemctl is-active "$UNIT" || true) != active ]] || state=after
  out=$R/home/steamos/thor-heat-$state-$(date +%m%d-%H%M).txt
  mkdir -p "$R/run/thor-heat"
  recorder >"$R/run/thor-heat/report.py"
  systemctl stop thor-heat-report.service 2>/dev/null || true
  systemd-run --quiet --collect --unit=thor-heat-report --nice=10 \
    /usr/bin/python3 "$R/run/thor-heat/report.py" "$1" "$out" "$state" "$R"
  echo "Recording for $1 minutes. Go back to Game Mode and play as usual, unplugged."
  echo "The report is $out, written once a minute."
}

bundle() {                             # <file>
  local repo path
  repo=$(cd "$(dirname "$0")/.." && pwd); [[ ! -e $1 ]] || die "$1 exists already."
  TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
  while IFS='|' read -r _ path _ _; do
    mkdir -p "$TMP/files/${path%/*}"; git -C "$repo" show "$COMMIT:$path" >"$TMP/files/$path"
  done < <(rows '[a-z]*')
  FROM=$TMP/files; mkdir "$TMP/checked"; fetch "$TMP/checked"
  {
    cat "$0"; echo __FILES__
    tar -C "$TMP/files" --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 -c . | gzip -9n | base64
  } >"$1"
  echo "$1 carries the files of $COMMIT."
}

ACTION=install FROM='' FORCE='' WITH='' ARGS=("$@")
while (($#)); do
  case $1 in
    --undo|--status) ACTION=${1#--} ;;
    --report) ACTION=report WITH=20; [[ ! ${2-} =~ ^[1-9][0-9]*$ ]] || { WITH=$2; shift; } ;;
    --bundle) ACTION=bundle WITH=${2:?--bundle needs a file name}; shift ;;
    --from) FROM=${2:?--from needs a folder}; shift ;;
    --force) FORCE=1 ;;
    *) die "Unknown option: $1" ;;
  esac
  shift
done
[[ -f $0 ]] || die "Save the script to a file first and run that (see its first lines)."
if [[ $ACTION == bundle ]]; then bundle "$WITH"; exit; fi
if [[ -z $R && $EUID != 0 ]]; then
  sudo -n true 2>/dev/null || echo "This needs your password. If you never set one, press Ctrl+C and run 'passwd' first."
  exec sudo bash "$0" "${ARGS[@]}"
fi
if [[ $ACTION == status ]]; then status; exit; fi
check_device
if [[ $ACTION == report ]]; then report "$WITH"; exit; fi
exec 9>"$R/run/konkr-update.lock"; flock -n 9 || die "An update is being prepared. Try again later."
check_no_game
if [[ $ACTION == undo ]]; then undo; else install_hotfix; fi
exit                                   # what --bundle appends is not for bash
