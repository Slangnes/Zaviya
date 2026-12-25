"""The Thor heat hotfix (hotfixes/v1.5-thor-heat.sh) on a fake root: it only
installs on the files it was made for, never edits the released ones, and
undoes itself. Run:
    python3 -m unittest -v tests.test_thor_heat_hotfix
"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "hotfixes/v1.5-thor-heat.sh"
KONKRD = "sm8650-overlay/usr/lib/konkr/konkrd"
LIMITS = "steamos-overlay/usr/lib/steamos-arm/power_limits.py"
PAGE = "dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/qml/Main.qml"
LOADOUT = "external-and-mods/Decky/common/loadout/main.py"
PLUGIN = "home/steamos/homebrew/plugins/loadout/main.py"
PARTS = {KONKRD: "heat", LIMITS: "heat", PAGE: "bottom", LOADOUT: "loadout"}
UNIT = "usr/lib/systemd/system/thor-heat-hotfix.service"
LINK = "usr/lib/systemd/system/multi-user.target.wants/thor-heat-hotfix.service"
KEEP = "var/lib/steamos-arm/thor-heat"
# Logs every call; `show -p MainPID` answers from $PIDS, one line per call.
SYSTEMCTL = """#!/bin/bash
echo "$*" >> "$CALLS"
case "$1" in show) head -n1 "$PIDS"; sed -i 1d "$PIDS" ;; is-active) [[ $* == *--quiet* ]] || echo active ;; esac
exit 0
"""


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Hotfix(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root, self.repo = self.base / "root", self.base / "repo"
        self.old = {KONKRD: b"#!/usr/bin/env python3\n# released\n", LIMITS: b"MAX = 15\n", PAGE: b"Old {}\n", LOADOUT: b"OLD = 1\n"}
        self.new = {KONKRD: b"#!/usr/bin/env python3\n# fixed\n", LIMITS: b"MAX = 9\n", PAGE: b"New {}\n", LOADOUT: b"NEW = 1\n"}
        for rel in self.old:
            self.put(self.device(rel), self.old[rel])
            self.put(self.repo / rel, self.new[rel])
        self.put(self.root / "sys/firmware/devicetree/base/compatible", b"ayn,thor\0qcom,sm8550\0")
        (self.root / "run").mkdir()
        self.put(self.base / "bin/systemctl", SYSTEMCTL.encode(), 0o755)
        (self.base / "pids").write_text("100 200\n100 200\n" * 2)

    def put(self, path, data, mode=0o644):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(mode)

    def device(self, rel):
        return self.root / (PLUGIN if rel == LOADOUT else rel.split("/", 1)[1])

    def run_script(self, *args, script=SCRIPT, source=True, **env):
        table = "\n".join(f"{PARTS[r]}|{r}|{sha(self.old[r])}|{sha(self.new[r])}" for r in self.old)
        env = {**os.environ, "PATH": f"{self.base}/bin:{os.environ['PATH']}", "CALLS": str(self.base / "calls"),
               "PIDS": str(self.base / "pids"), "THOR_HEAT_ROOT": str(self.root), "THOR_HEAT_FILES": table,
               "THOR_HEAT_WAIT": "0", **env}
        return subprocess.run(["bash", str(script), *(["--from", str(self.repo)] if source else []), *args], env=env,
                              capture_output=True, text=True, timeout=30)

    def calls(self):
        return (self.base / "calls").read_text().splitlines()

    def assert_untouched(self):
        for rel, data in self.old.items():
            self.assertEqual(self.device(rel).read_bytes(), data, rel)
        self.assertFalse((self.root / UNIT).exists())
        self.assertFalse(os.path.lexists(self.root / LINK))
        self.assertEqual(list(self.root.glob("var/lib/steamos-arm/*")), [])

    def test_install_keeps_released_files_and_undo_leaves_nothing(self):
        self.device(LOADOUT).chmod(0o640)
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        unit = (self.root / UNIT).read_text()
        for rel in (KONKRD, LIMITS, PAGE):
            dst = "/" + rel.split("/", 1)[1]
            self.assertEqual(self.device(rel).read_bytes(), self.old[rel], "a released file was edited")
            self.assertEqual((self.root / KEEP / f"files{dst}").read_bytes(), self.new[rel])
            self.assertIn(f"ExecStart=/usr/bin/mount --bind /{KEEP}/files{dst} {dst}\n", unit)
            self.assertIn(f"ExecStopPost=-/usr/bin/umount --lazy {dst}\n", unit)
        # Decky could not remove a plugin with a mount in it: this one is swapped
        self.assertNotIn("homebrew", unit)
        self.assertEqual(self.device(LOADOUT).read_bytes(), self.new[LOADOUT])
        self.assertEqual(self.device(LOADOUT).stat().st_mode & 0o777, 0o640)
        self.assertEqual(os.readlink(self.root / LINK), "../thor-heat-hotfix.service")
        self.assertRegex(unit, r"(?m)^Before=konkrd\.service .*display-manager\.service$")
        calls = self.calls()
        self.assertLess(calls.index("daemon-reload"), calls.index("start thor-heat-hotfix.service"))
        for unit in ("konkrd.service", "steamos-arm-power.service", "thor-backlightd.service"):
            self.assertLess(calls.index("start thor-heat-hotfix.service"), calls.index(f"restart {unit}"))
            # else a crash loop makes systemd refuse the start that rolls it back
            self.assertLess(calls.index(f"reset-failed {unit}"), calls.index(f"restart {unit}"))
        self.assertFalse(any(re.search(r"gamescope|steam\.service|inputplumber|sddm", c) for c in calls),
                         "restarting that would end a running game")
        r = self.run_script("--undo")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assert_untouched()

    def test_goes_back_when_a_daemon_keeps_crashing(self):
        for pids in ("100 200\n0 200\n", "100 200\n100 300\n", "\n\n"):
            with self.subTest(pids):
                (self.base / "pids").write_text(pids)
                self.assertEqual(self.run_script().returncode, 1)
                self.assert_untouched()

    def test_refusals_change_nothing(self):
        cases = {
            "lite": lambda: self.put(self.root / "sys/firmware/devicetree/base/compatible", b"ayn,thor-lite\0qcom,sm8250\0"),
            "update waiting": lambda: self.put(self.root / "var/lib/konkr-update/pending", b"x\n"),
            "game": lambda: self.put(self.root / "run/konkr/game.json", b'{"appid": 620}'),
            "damaged download": lambda: self.put(self.repo / KONKRD, b"half a fi"),
            "damaged page": lambda: self.put(self.repo / PAGE, b"half a fi"),
        }
        for name, prepare in cases.items():
            with self.subTest(name):
                self.setUp()
                prepare()
                self.assertEqual(self.run_script().returncode, 1)
                self.assert_untouched()
        with self.subTest("other release"):
            self.setUp()
            self.put(self.device(LIMITS), b"# v1.6\n")
            self.assertEqual(self.run_script().returncode, 1)
            self.assertFalse((self.root / UNIT).exists())
            self.assertEqual(self.device(LOADOUT).read_bytes(), self.old[LOADOUT])

    def test_a_part_that_does_not_fit_is_left_out(self):
        self.put(self.device(PAGE), b"My own {}\n")
        self.device(LOADOUT).unlink()                       # removed in Decky
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('Leaving out the part "bottom"', r.stdout)
        unit = (self.root / UNIT).read_text()
        self.assertIn("/usr/lib/konkr/konkrd", unit)
        self.assertNotIn("qml", unit)
        self.assertFalse(self.device(LOADOUT).exists())
        self.assertEqual(self.run_script("--undo").returncode, 0)
        self.assertEqual(self.device(PAGE).read_bytes(), b"My own {}\n")
        self.assertFalse(self.device(LOADOUT).exists())

    def test_undo_after_an_update_leaves_its_plugin_alone(self):
        self.assertEqual(self.run_script().returncode, 0)
        (self.root / UNIT).unlink()                         # what an official update does
        (self.root / LINK).unlink()
        self.assertEqual(self.run_script("--undo").returncode, 0)
        self.assertEqual(self.device(LOADOUT).read_bytes(), self.new[LOADOUT])
        self.assertFalse((self.root / KEEP).exists())

    def test_installing_again_replaces_it(self):
        self.assertEqual(self.run_script().returncode, 0)
        self.new[KONKRD] = b"#!/usr/bin/env python3\n# fixed twice\n"
        self.new[LOADOUT] = b"NEW = 2\n"
        for rel in (KONKRD, LOADOUT):
            self.put(self.repo / rel, self.new[rel])
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.root / KEEP / "files/usr/lib/konkr/konkrd").read_bytes(), self.new[KONKRD])
        self.assertEqual(self.device(LOADOUT).read_bytes(), self.new[LOADOUT])
        self.assertEqual(self.run_script("--undo").returncode, 0)
        self.assert_untouched()

    def test_a_bundle_carries_the_files_of_its_commit(self):
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false"]
        self.put(self.repo / "hotfixes/v1.5-thor-heat.sh", SCRIPT.read_bytes(), 0o755)
        for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "fixed files"]):
            subprocess.run([*git, *cmd], check=True, capture_output=True)
        commit = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        self.put(self.repo / KONKRD, b"# a later version\n")
        out = self.base / "thor-heat.sh"
        r = self.run_script("--bundle", str(out), script=self.repo / "hotfixes/v1.5-thor-heat.sh", source=False, THOR_HEAT_COMMIT=commit)
        self.assertEqual(r.returncode, 0, r.stderr)
        # and it installs without the checkout and without a network
        self.put(self.base / "bin/curl", b"#!/bin/sh\nexit 9\n", 0o755)
        r = self.run_script(script=out, source=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.root / KEEP / "files/usr/lib/konkr/konkrd").read_bytes(), self.new[KONKRD])
        self.assertEqual(self.device(LOADOUT).read_bytes(), self.new[LOADOUT])

    def test_the_report_has_the_numbers(self):
        for path, text in {
            "sys/class/thermal/thermal_zone0/type": "cpu-7-top-thermal", "sys/class/thermal/thermal_zone0/temp": "61500",
            "sys/class/thermal/thermal_zone1/type": "gpuss-0-thermal", "sys/class/thermal/thermal_zone1/temp": "58200",
            "sys/class/thermal/thermal_zone2/type": "cpu-0-thermal", "sys/class/thermal/thermal_zone2/temp": "-274000",
            "sys/class/hwmon/hwmon3/name": "pwmfan", "sys/class/hwmon/hwmon3/pwm1": "102",
            "sys/class/power_supply/battery/type": "Battery", "sys/class/power_supply/battery/status": "Discharging",
            "sys/class/power_supply/battery/current_now": "-1500000", "sys/class/power_supply/battery/voltage_now": "4000000",
            "sys/devices/system/cpu/cpufreq/policy3/related_cpus": "3 4 5 6",
            "sys/devices/system/cpu/cpufreq/policy3/scaling_cur_freq": "1286400",
            "sys/devices/system/cpu/cpufreq/policy3/scaling_max_freq": "2323200",
            "sys/class/devfreq/3d00000.gpu/cur_freq": "401000000", "sys/class/devfreq/3d00000.gpu/max_freq": "680000000",
            "proc/stat": "cpu  100 0 100 800 0 0 0 0 0 0\nprocesses 500\n", "proc/cmdline": "root=PARTUUID=secret quiet",
            "proc/sys/kernel/osrelease": "7.0.14", "run/konkr/game.json": '{"appid": 1546970}',
            "var/lib/konkrd/state.json": '{"profile": "balanced"}',
        }.items():
            self.put(self.root / path, text.encode() + b"\n")
        # systemd-run would start it in the background; here it runs, for two seconds
        self.put(self.base / "bin/systemd-run", b'#!/bin/bash\nwhile [[ $1 == --* ]]; do shift; done\nexec "$1" "$2" 0.03 "${@:4}"\n', 0o755)
        # asked for the display after the first look: the game starts in between, and somebody plugs the Thor in
        self.put(self.base / "bin/runuser", b"""#!/bin/sh
mkdir -p "$THOR_HEAT_ROOT/proc/42"
echo '42 (GTA (3).exe) R 1 1 1 0 -1 0 0 0 0 0 100 20 0 0 20 0 1 0 5 0 0' >"$THOR_HEAT_ROOT/proc/42/stat"
echo Charging >"$THOR_HEAT_ROOT/sys/class/power_supply/battery/status"
echo 'GAMESCOPE_FPS_LIMIT(CARDINAL) = 60'
echo 'GAMESCOPE_DYNAMIC_REFRESH:  not found.'
echo 'GAMESCOPE_LIMITER_FEEDBACK(CARDINAL) = 1'
""", 0o755)
        self.put(self.root / "home/steamos/.local/state/steamos-arm/sessions.json", json.dumps([
            {"appid": 620, "name": "x", "end": 1700000000, "minutes": 61, "wh": 1.0, "fps": 44},
            {"appid": 1546970, "name": "x", "end": 4000000000, "minutes": 23, "wh": 1.0, "fps": 57}]).encode())
        self.put(self.base / "bin/journalctl", b"#!/bin/sh\necho 'Dec 25 20:31:02 thor konkrd[1]: heat: cpu 80 C, ceiling 1920 MHz'\n"
                                              b"echo 'Dec 25 20:31:03 thor konkrd[1]: request socket: x'\n", 0o755)
        r = self.run_script("--report", "30", THOR_HEAT_STEP="0.2")
        self.assertEqual(r.returncode, 0, r.stderr)
        [report] = (self.root / "home/steamos").glob("thor-heat-after-*.txt")
        text = report.read_text()
        for line in (r"game 1546970, balanced, 0\.0 min", r"CPU °C +61\.5 +61\.5 +61\.5", r"GPU °C +58\.2", r"fan % +40\.0",
                     r"  battery W +6\.0", r"into battery W +6\.0", r"CPU 3-6 GHz +1\.29", r"CPU 3-6 GHz, limit +2\.32", r"GPU MHz +401", r"GPU MHz, limit +680",
                     r"processes started/min +0", r"GTA \(3\)\.exe \d+\.\d%", r"display: FPS_LIMIT = 60, LIMITER_FEEDBACK = 1\n",
                     r"game 1546970 closed after 23 min, 57 fps on average",
                     r"20:31:02 heat: cpu 80 C"):
            self.assertRegex(text, line)
        self.assertNotIn("secret", text)
        self.assertNotIn("request socket", text)
        self.assertNotIn("game 620", text)

    def test_the_file_table_is_filled_in(self):
        text = SCRIPT.read_text()
        rows = [line.split("|") for line in re.search(r"FILES=\$\{THOR_HEAT_FILES:-'\n(.*?)'\}", text, re.S).group(1).split()]
        self.assertGreater(len(rows), 3)
        for part, path, old, new in rows:
            self.assertIn(part, ("heat", "bottom", "sound", "loadout"))
            self.assertTrue((ROOT / path).is_file(), path)
            self.assertRegex(old, r"^[0-9a-f]{64}$")
            self.assertRegex(new, r"^[0-9a-f]{64}$", f"{path}: no checksum of the fixed file")
        self.assertRegex(text, r"(?m)^COMMIT=\$\{THOR_HEAT_COMMIT:-[0-9a-f]{40}\}$", "the download is not pinned to a commit")


if __name__ == "__main__":
    unittest.main()
