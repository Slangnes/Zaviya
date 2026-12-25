"""AYN Thor heat: fan curves, clock ceilings and the heat limit in konkrd, the
top screen's 60 Hz default, and what used to run in the background. Run:
    python3 -m unittest -v tests.test_thor_heat

konkrd's own code runs on a fake sysfs with the Thor's clocks. HeatSettles puts
a rough thermal model behind it, from power figures measured on a Thor. It
checks that the limit settles, not which temperature a real one reaches.
"""
import asyncio
import contextlib
import fnmatch
import http.client
import importlib.machinery
import importlib.util
import itertools
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CONTROL = ROOT / "external-and-mods/Decky/sm8650/konkr-control"
SESSION = ROOT / "steamos-overlay/usr/lib/steamos/gamescope-session"
sys.path.insert(0, str(ROOT / "steamos-overlay/usr/lib/steamos-arm"))
import power_limits  # noqa: E402


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(mod)
    return mod


konkrd = load("konkrd", ROOT / "sm8650-overlay/usr/lib/konkr/konkrd")
panel_modes = load("panel_modes", ROOT / "steamos-overlay/usr/lib/steamos/panel-modes")

CPUFREQ = "/sys/devices/system/cpu/cpufreq"
GPU = "/sys/class/devfreq/3d00000.gpu"
COMPATIBLE = "/sys/firmware/devicetree/base/compatible"
THOR = "ayn,thor\0qcom,qcs8550\0qcom,sm8550"
THOR_LITE = "ayn,thor-lite\0qcom,sm8250"
ODIN2 = "ayn,odin2\0qcom,qcs8550\0qcom,sm8550"
# cluster: cores, capacity, clocks (kHz) as Linux offers them: the X3's 3187200
# is a boost step, and boost is off
CLUSTERS = {
    "policy0": ("0 1 2", 326, [307200, 1113600, 1785600, 2016000]),
    "policy3": ("3 4 5 6", 693, [499200, 614400, 729600, 844800, 940800, 1056000, 1171200, 1286400, 1401600,
                                 1536000, 1651200, 1785600, 1920000, 2054400, 2188800, 2323200, 2457600,
                                 2592000, 2707200, 2803200]),
    "policy7": ("7", 1024, [595200, 729600, 864000, 998400, 1132800, 1248000, 1363200, 1478400, 1593600,
                            1708800, 1843200, 1977600, 2092800, 2227200, 2342400, 2476800, 2592000, 2726400,
                            2841600, 2956800]),
}
GPU_MHZ = [220, 295, 348, 401, 475, 550, 615, 680]
QUIET = [(n, 45.0) for n in ("cpu3-top-thermal", "cpu7-top-thermal", "cpuss0-thermal", "gpuss-0-thermal")]


def zones(cpu=45.0, gpu=45.0):
    return [(f"cpu{n}-top-thermal", cpu) for n in range(3, 8)] + [(f"gpuss-{n}-thermal", gpu) for n in range(4)]


class Device:
    """A handheld's sysfs in a dict, with konkrd and power_limits reading and
    writing it, on a clock the test moves."""

    def __init__(self, compatible=THOR):
        self.t = 1000.0
        self.writes = []
        self.lines = []
        self.fs = {COMPATIBLE: compatible, f"{GPU}/available_frequencies": " ".join(f"{m}000000" for m in GPU_MHZ),
                   f"{GPU}/max_freq": "680000000", f"{GPU}/min_freq": "220000000"}
        for pol, (cores, capacity, clocks) in CLUSTERS.items():
            self.fs.update({f"{CPUFREQ}/{pol}/{f}": str(v) for f, v in {
                "related_cpus": cores, "scaling_available_frequencies": " ".join(map(str, clocks)),
                "scaling_available_governors": "performance schedutil", "cpuinfo_min_freq": clocks[0],
                "cpuinfo_max_freq": clocks[-1], "scaling_min_freq": clocks[0], "scaling_max_freq": clocks[-1]}.items()})
            self.fs.update({f"/sys/devices/system/cpu/cpu{c}/cpu_capacity": str(capacity) for c in cores.split()})

    def rd(self, path, default=""):
        return self.fs.get(path, default)

    def wr(self, path, value):
        self.fs[path] = str(value)
        self.writes.append((path, str(value)))
        return True

    def glob(self, pattern, **_):
        depth = len(pattern.split("/"))
        return sorted({p for p in ("/".join(f.split("/")[:depth]) for f in self.fs) if fnmatch.fnmatchcase(p, pattern)})

    @contextlib.contextmanager
    def running(self, appid=0):
        chip = "sm8250" if "sm8250" in self.fs[COMPATIBLE] else "sm8550"
        konkrd.is_thor.cache_clear()
        patches = [mock.patch.object(konkrd, "rd", self.rd), mock.patch.object(konkrd, "wr", self.wr),
                   mock.patch.object(power_limits, "_rd", self.rd), mock.patch.object(power_limits, "_wr", self.wr),
                   mock.patch.object(power_limits, "chip", lambda: chip), mock.patch("glob.glob", self.glob),
                   mock.patch.object(konkrd, "log", self.lines.append), mock.patch.object(konkrd, "CURRENT_APPID", appid),
                   mock.patch.object(konkrd, "is_sm8550", lambda: chip == "sm8550"),
                   mock.patch.object(konkrd, "find_fan", lambda: "/fan"), mock.patch.object(konkrd, "hottest_zone", str),
                   mock.patch.object(konkrd, "notify_desktop", lambda *_: None),
                   mock.patch.object(konkrd.Fan, "status", lambda *_: None),
                   mock.patch.object(konkrd.time, "monotonic", lambda: self.t),
                   mock.patch.object(konkrd.time, "clock_gettime", lambda *_: self.t)]
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            try:
                yield self
            finally:
                konkrd.is_thor.cache_clear()

    def daemon(self, heat=True, **state):
        """A Daemon without its input devices, threads and sockets."""
        d = object.__new__(konkrd.Daemon)
        d.conf = konkrd.load_conf()
        d.conf.set("heat", "limit", "yes" if heat else "no")
        d.st = {"profile": "balanced", "rgb": {}, "fan": {}, **state}
        d.heat = konkrd.HeatLimit(d.conf)
        d.games = types.SimpleNamespace(done=set(), perf={})
        d.leds = types.SimpleNamespace(flash=lambda *_: None, apply_sticks=lambda *_: None)
        return d

    def cpu_max(self, name):
        return int(self.fs[f"{CPUFREQ}/{name}/scaling_max_freq"])

    def gpu(self):
        return int(self.fs[f"{GPU}/min_freq"]) // 10**6, int(self.fs[f"{GPU}/max_freq"]) // 10**6


def ayn_smart_fan(temp):
    """AYN's automatic fan mode, percent (firmware 1.0.0.492)."""
    points = [(45, 20), (65, 45), (85, 70), (105, 100)]
    if temp <= 45:
        return 20.0
    for (t0, p0), (t1, p1) in zip(points, points[1:]):
        if temp <= t1:
            return p0 + (p1 - p0) * (temp - t0) / (t1 - t0)
    return 100.0


class FanCurves(unittest.TestCase):
    def test_balanced_and_turbo_never_blow_less_than_ayns_automatic_mode(self):
        for name in ("balanced", "turbo"):
            for temp in range(20, 111):
                got = konkrd.curve_pwm(konkrd.THOR_FAN_CURVES[name], temp) / 2.55
                self.assertGreaterEqual(got + 0.5, ayn_smart_fan(temp), f"{name} at {temp} C")

    def test_profiles_are_ordered_and_rise(self):
        curves = konkrd.THOR_FAN_CURVES
        for temp in range(20, 111):
            silent, balanced, turbo = (konkrd.curve_pwm(curves[p], temp) for p in konkrd.PROFILES)
            self.assertLessEqual(silent, balanced)
            self.assertLessEqual(balanced, turbo)
        for curve in curves.values():
            self.assertEqual(curve, sorted(curve))
            self.assertEqual([pwm for _, pwm in curve], sorted(pwm for _, pwm in curve))
            self.assertEqual(curve[-1][1], 255)

    def test_only_the_thor_gets_them(self):
        for compatible, curves in ((THOR, konkrd.THOR_FAN_CURVES), (THOR_LITE, konkrd.FAN_CURVES),
                                   (ODIN2, konkrd.FAN_CURVES), ("", konkrd.FAN_CURVES)):
            with Device(compatible).running():
                self.assertIs(konkrd.builtin_curves(), curves)
                self.assertIs(konkrd.fan_curve("balanced", {}), curves["balanced"])

    def test_a_curve_of_your_own_still_wins(self):
        with Device().running() as dev:
            fan = konkrd.Fan(konkrd.load_conf())
            mine = {"curve": "mine", "curves": {"mine": [[30, 90], [90, 100]]}, "reaction": "instant"}
            for _ in range(40):
                dev.t += 3
                fan.tick("balanced", zones(50, 50), mine)
            self.assertGreaterEqual(int(dev.fs["/fan/pwm1"]), 230)

    def test_a_broken_curve_of_your_own_is_as_none(self):
        speeds = []
        for own in ({}, {"curve": "mine", "curves": {"mine": "broken"}}):
            with Device().running() as dev:
                fan = konkrd.Fan(konkrd.load_conf())
                for _ in range(120):
                    dev.t += 1
                    fan.tick("balanced", zones(66, 60), own)
                speeds.append(dev.fs["/fan/pwm1"])
        self.assertEqual(speeds[0], speeds[1])

    def test_fan_follows_the_three_hottest_and_fails_safe(self):
        self.assertEqual(konkrd.curve_temp_c([("cpu0", 90.0), ("cpu1", 60.0), ("cpu2", 60.0), ("cpu3", 20.0)]), (70.0, 90.0))
        with Device().running() as dev:
            konkrd.Fan(konkrd.load_conf()).tick("balanced", [])       # no sensor can be read
            self.assertEqual(dev.fs["/fan/pwm1"], "255")


class Ceilings(unittest.TestCase):
    def test_profiles_on_the_thor(self):
        for profile, mid, x3 in (("silent", 1785600, 1843200), ("balanced", 2323200, 2476800), ("turbo", 2803200, 2956800)):
            with Device().running() as dev:
                dev.daemon(profile=profile).apply_profile()
                self.assertEqual((dev.cpu_max("policy3"), dev.cpu_max("policy7")), (mid, x3), profile)
                self.assertEqual(dev.cpu_max("policy0"), 2016000)

    def test_other_devices_keep_their_full_clocks(self):
        for compatible, profile in itertools.product((THOR_LITE, ODIN2), konkrd.PROFILES):
            with Device(compatible).running() as dev:
                d = dev.daemon(profile=profile)
                d.apply_profile()
                for _ in range(600):
                    dev.t += 1
                    d.heat.tick(profile, zones(99, 99))
                for pol, (_, _, clocks) in CLUSTERS.items():
                    self.assertEqual(dev.cpu_max(pol), clocks[-1], (compatible, profile, pol))
                self.assertEqual(dev.gpu()[1], 550 if profile == "silent" else 680)

    def test_the_lowest_of_profile_tdp_and_game_limit_wins(self):
        for profile, tdp, share in itertools.product(konkrd.PROFILES, (None, 4, 6, 8, 11, 15), (None, 30, 75, 100)):
            game = {"perf_games": {"5": {"cpu_max": share}}} if share else {}
            with Device().running(appid=5) as dev:
                tdp_only = power_limits.apply({"tdp": tdp})[0]
                dev.daemon(profile=profile, tdp=tdp, **game).apply_profile()
                for pol, (_, _, clocks) in CLUSTERS.items():
                    want = min(tdp_only.get(f"{CPUFREQ}/{pol}", clocks[-1]), konkrd.THOR_CPU_MAX[profile].get(pol, clocks[-1]),
                               max(f for f in clocks if f <= clocks[-1] * (share or 100) / 100))
                    self.assertEqual(dev.cpu_max(pol), want, (profile, tdp, share, pol))

    def test_a_ceiling_that_applies_late_is_not_read_back(self):
        # The kernel applies scaling_max_freq a moment after the write.
        with Device().running(appid=5) as dev:
            late = {f: v for f, v in dev.fs.items() if f.endswith("scaling_max_freq")}
            with mock.patch.object(konkrd, "rd", lambda p, d="": late.get(p) or dev.rd(p, d)), \
                 mock.patch.object(power_limits, "_rd", lambda p, d="": late.get(p) or dev.rd(p, d)):
                tdp_only = power_limits.apply({"tdp": 5})[0]
                dev.daemon(profile="turbo", tdp=5, perf_games={"5": {"cpu_max": 90}}).apply_profile()
            self.assertEqual(dev.cpu_max("policy3"), tdp_only[f"{CPUFREQ}/policy3"])

    def test_nor_is_the_old_one_from_silent_to_turbo(self):
        with Device().running() as dev:
            d = dev.daemon(profile="silent")
            d.apply_profile()
            late = {f: v for f, v in dev.fs.items() if f.endswith("scaling_max_freq")}
            d.st["profile"] = "turbo"
            with mock.patch.object(konkrd, "rd", lambda p, d="": late.get(p) or dev.rd(p, d)), \
                 mock.patch.object(power_limits, "_rd", lambda p, d="": late.get(p) or dev.rd(p, d)):
                d.apply_profile()
            self.assertEqual((dev.cpu_max("policy3"), dev.cpu_max("policy7")), (2803200, 2956800))

    def test_only_turbo_pins_the_big_cores(self):
        for profile, big in (("silent", "schedutil"), ("balanced", "schedutil"), ("turbo", "performance")):
            with Device().running() as dev:
                dev.daemon(profile=profile).apply_profile()
                self.assertEqual([dev.fs[f"{CPUFREQ}/policy{n}/scaling_governor"] for n in (0, 3, 7)], ["schedutil", big, big])


class GpuRange(unittest.TestCase):
    def test_a_tdp_limit_does_not_raise_silents_ceiling(self):
        with Device().running() as dev:
            dev.daemon(profile="silent").apply_profile()
            silent = dev.gpu()[1]
            dev.daemon(profile="silent", tdp=14).apply_profile()
            self.assertLessEqual(dev.gpu()[1], silent)

    def test_tdp_limit_survives_a_games_own_range(self):
        with Device().running() as dev:
            dev.daemon(tdp=8).apply_profile()
            limited = dev.gpu()[1]
        self.assertLess(limited, 680)
        with Device().running(appid=5) as dev:
            dev.daemon(tdp=8, perf_games={"5": {"gpu_min": 0, "gpu_max": 100}}).apply_profile()
            self.assertEqual(dev.gpu(), (220, limited))

    def test_a_games_own_range_stands_in_for_the_profiles(self):
        with Device().running(appid=5) as dev:
            dev.daemon(profile="silent", perf_games={"5": {"gpu_max": 100}}).apply_profile()
            self.assertEqual(dev.gpu(), (220, 680))
            dev.daemon(profile="turbo", perf_games={"5": {"gpu_min": 0, "gpu_max": 43}}).apply_profile()
            self.assertEqual(dev.gpu(), (220, 401))

    def test_a_manual_clock_is_held(self):
        with Device().running(appid=5) as dev:
            d = dev.daemon(gpu_manual_mhz=550, tdp=5, perf_games={"5": {"gpu_max": 50}})
            d.apply_profile()
            self.assertEqual(dev.gpu(), (550, 550))
            for _ in range(600):
                dev.t += 1
                d.heat.tick("balanced", zones(60, 99))
            self.assertEqual(dev.gpu(), (550, 550))


class HeatLimit(unittest.TestCase):
    def hot(self, dev, d, seconds, cpu=45.0, gpu=45.0, profile=None):
        for _ in range(seconds):
            dev.t += 1
            d.heat.tick(profile or d.profile_now(), zones(cpu, gpu))

    def test_cool_games_are_left_alone(self):
        with Device().running() as dev:
            d = dev.daemon()
            d.apply_profile()
            dev.writes.clear()
            self.hot(dev, d, 1800, 70, 70)
            self.assertEqual(dev.writes, [])

    def test_a_short_burst_is_not_heat(self):
        with Device().running() as dev:
            d = dev.daemon()
            d.apply_profile()
            self.hot(dev, d, 300, 62, 60)
            dev.writes.clear()
            self.hot(dev, d, 12, 80, 60)          # a loading screen
            self.hot(dev, d, 120, 62, 60)
            self.assertEqual(dev.writes, [])

    def test_only_the_hot_side_slows_down_and_gets_everything_back(self):
        with Device().running() as dev:
            d = dev.daemon()
            d.apply_profile()
            full = dict(dev.fs)
            self.hot(dev, d, 300, 82, 60)
            self.assertEqual((dev.cpu_max("policy3"), dev.cpu_max("policy7")), (2054400, 2092800))
            self.assertEqual(dev.gpu(), (220, 680))
            self.assertEqual(dev.cpu_max("policy0"), 2016000)
            self.hot(dev, d, 300, 82, 82)
            self.assertEqual(dev.gpu(), (220, 401))
            self.hot(dev, d, 300, 45, 45)
            self.assertEqual({f: v for f, v in dev.fs.items() if full.get(f) != v}, {})

    def test_each_step_gets_time_to_show(self):
        with Device().running() as dev:
            d = dev.daemon()
            d.apply_profile()
            for cpu, gap in ((82, 4), (64, 8)):         # too hot, then 12 °C below the target
                moved, step = [], d.heat.step["cpu"]
                for _ in range(300):
                    self.hot(dev, d, 1, cpu)
                    if d.heat.step["cpu"] != step:
                        moved.append(dev.t)
                        step = d.heat.step["cpu"]
                self.assertGreater(len(moved), 1)
                self.assertGreaterEqual(min(b - a for a, b in zip(moved, moved[1:])), gap)

    def test_far_over_the_target_it_uses_the_whole_ladder(self):
        with Device().running() as dev:
            d = dev.daemon()
            d.apply_profile()
            self.hot(dev, d, 60, 95, 60)
            self.assertEqual((dev.cpu_max("policy3"), dev.cpu_max("policy7")), konkrd.HEAT_CPU_STEPS[-1])

    def test_never_above_what_profile_steam_and_game_allow(self):
        import random
        rng = random.Random(5)
        for profile, tdp in itertools.product(konkrd.PROFILES, (None, 8, 10)):
            with Device().running(appid=5) as dev:
                d = dev.daemon(profile=profile, tdp=tdp, perf_games={"5": {"cpu_max": 85, "gpu_max": 80}})
                d.apply_profile()
                base = {f: int(v) for f, v in dev.fs.items() if f.endswith(("scaling_max_freq", f"{GPU}/max_freq"))}
                dev.writes.clear()
                for _ in range(40):
                    self.hot(dev, d, rng.randrange(5, 90), rng.uniform(40, 100), rng.uniform(40, 100))
                self.assertTrue(dev.writes)
                for path, value in dev.writes:
                    self.assertLessEqual(int(value), base[path], path)

    def test_a_reload_keeps_the_limit_and_another_profile_drops_it(self):
        with Device().running() as dev:
            d = dev.daemon()
            d.apply_profile()
            self.hot(dev, d, 300, 82, 82)
            limited = (dev.cpu_max("policy3"), dev.gpu()[1])
            d.apply_profile(flash=False)            # Steam changed something, konkrd re-reads its state
            self.assertEqual((dev.cpu_max("policy3"), dev.gpu()[1]), limited)
            d.st["profile"] = "turbo"
            d.apply_profile()
            self.assertEqual((dev.cpu_max("policy3"), dev.gpu()[1]), (2803200, 680))

    def test_another_game_does_not_wait_for_the_last_one(self):
        with Device().running() as dev:
            d = dev.daemon()
            d.apply_profile()
            d.heat.wait["cpu"], d.heat.failed["cpu"] = konkrd.HEAT_TRY_MAX_S, 3
            d.apply_profile(flash=False)
            self.assertEqual((d.heat.wait["cpu"], d.heat.failed["cpu"]), (konkrd.HEAT_TRY_S, -1))

    def test_a_step_that_held_for_a_minute_was_no_failed_try(self):
        with Device().running() as dev:
            d = dev.daemon()
            d.apply_profile()
            self.hot(dev, d, 300, 82)
            self.assertEqual(d.heat.step["cpu"], 5)
            d.heat.failed["cpu"], d.heat.wait["cpu"] = 4, 240       # one step more was too much, twice
            self.hot(dev, d, 240, 62)
            self.assertEqual(d.heat.step["cpu"], 5)
            self.hot(dev, d, 120, 62)                               # that step, a minute, and then the others
            self.assertEqual(d.heat.step["cpu"], 0)
            self.hot(dev, d, 60, 62)
            self.hot(dev, d, 60, 82)
            self.assertGreater(d.heat.step["cpu"], 2)
            self.hot(dev, d, 130, 62)                               # and no waiting for the last one either
            self.assertEqual(d.heat.step["cpu"], 0)

    def test_a_thermal_limit_of_the_kernel_is_not_taken_for_the_ceiling(self):
        # max_freq reads back what is in force, the kernel's own limit included.
        with Device().running() as dev:
            d = dev.daemon()
            real = dev.rd
            with mock.patch.object(power_limits, "_rd", lambda p, dflt="": "475000000" if p == f"{GPU}/max_freq" else real(p, dflt)):
                d.apply_profile()
            self.hot(dev, d, 300, 45, 82)
            self.hot(dev, d, 300, 45, 45)
            self.assertEqual(dev.gpu()[1], 680)

    def test_nothing_is_written_in_standby(self):
        with Device().running() as dev:
            d = dev.daemon()
            d.apply_profile()
            self.hot(dev, d, 300, 82, 82)
            dev.writes.clear()
            for _ in range(600):
                dev.t += 1
                d.heat.tick("balanced", zones(30, 30), standby=True)
            self.assertEqual(dev.writes, [])

    def test_switched_off(self):
        with Device().running() as dev:
            d = dev.daemon(heat=False)
            d.apply_profile()
            dev.writes.clear()
            self.hot(dev, d, 600, 99, 99)
            self.assertEqual(dev.writes, [])
            self.assertEqual(dev.cpu_max("policy3"), 2323200)      # the profile's ceiling stays

    def test_the_shipped_setting_is_on(self):
        # without the section too: the hotfix leaves release 1.5's file alone
        for conf in (str(ROOT / "sm8650-overlay/etc/konkrd.conf"), "/nonexistent"):
            with mock.patch.object(konkrd, "CONF", conf):
                self.assertTrue(konkrd.load_conf().getboolean("heat", "limit"))

    def test_the_temperatures(self):
        self.assertEqual(konkrd.HEAT_TARGET_C, {"silent": 68, "balanced": 76, "turbo": 88})


def line(points, x):
    if x <= points[0][0]:
        return points[0][1] * x / points[0][0]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return points[-1][1]


class Heated(Device):
    """The fake Thor, warming up. Watts at MHz: four busy middle cores, one
    busy X3, the GPU flat out (lucker6/ayn-thor-gki, FINDINGS.md)."""
    MID = [(500, .4), (1000, .95), (1500, 1.65), (1920, 2.30), (2323, 2.83), (2803, 3.98)]
    X3 = [(600, .3), (1000, .55), (1500, .95), (2093, 1.52), (2842, 2.07), (2957, 2.45), (3187, 4.3)]
    GPU = [(220, 1.05), (295, 1.5), (348, 1.9), (401, 2.37), (475, 3.51), (550, 4.05), (615, 4.85), (680, 5.74)]
    AIR = [(.001, 14.0), (.2, 8.2), (.3, 6.2), (.4, 5.6), (.6, 5.0), (1.0, 4.95)]        # K/W by fan speed

    def __init__(self, room, mid, x3, gpu):
        super().__init__()
        self.fs["/fan/pwm1"] = "51"
        self.room, self.busy, self.board, self.dies = room, (mid, x3, gpu), room + 12.0, None
        self.t = 0.0

    def second(self):
        """One second on: the watts, and the sensors."""
        mid, x3, gpu = self.busy
        watts = (line(self.MID, self.cpu_max("policy3") / 1000) / 4 * mid, line(self.X3, self.cpu_max("policy7") / 1000) * x3,
                 line(self.GPU, self.gpu()[1]) * gpu)
        self.board += (1.6 + sum(watts) - (self.board - self.room) / line(self.AIR, max(.001, int(self.fs["/fan/pwm1"]) / 255))) / 38
        want = [self.board + 1.5 + k * w for k, w in zip((4.2, 9.0, 3.0), watts)]
        self.dies = want if self.dies is None else [d + (w - d) / 1.8 for d, w in zip(self.dies, want)]
        self.t += 1
        cores, prime, graphics = self.dies
        return ([(f"cpu{n}-top-thermal", cores + (n - 4) * .5) for n in range(3, 7)]
                + [(f"cpu7-{p}-thermal", prime) for p in ("top", "middle", "bottom")]
                + [(f"gpuss-{n}-thermal", graphics) for n in range(4)])


class HeatSettles(unittest.TestCase):
    """45 minutes of a game, with konkrd's fan and heat limit."""

    def play(self, profile, room, mid=0.0, x3=0.0, gpu=0.0, heat=True, boost=False):
        """The hottest of the last 15 minutes, CPU and GPU, and how often the clocks moved in them."""
        dev = Heated(room, mid, x3, gpu)
        if boost:
            dev.fs[f"{CPUFREQ}/policy7/cpuinfo_max_freq"] = "3187200"
        with dev.running():
            d = dev.daemon(profile=profile, heat=heat)
            d.apply_profile()
            fan = konkrd.Fan(d.conf)
            moves, last, cpu, graphics = 0, None, 0.0, 0.0
            for _ in range(2700):
                now = dev.second()
                fan.tick(profile, now, {})
                d.heat.tick(profile, now)
                if dev.t > 1800:
                    moves += d.heat.step != last
                    cpu, graphics = max(cpu, *dev.dies[:2]), max(graphics, dev.dies[2])
                last = dict(d.heat.step)
        return cpu, graphics, moves

    def test_games_stay_near_the_target_and_the_clocks_settle(self):
        loads = {"light, no frame limit": dict(mid=.5, x3=1, gpu=1), "GPU only": dict(gpu=1),
                 "a thread that never sleeps": dict(mid=1, x3=1, gpu=.2), "four busy cores": dict(mid=3, x3=1, gpu=.25),
                 "one busy thread": dict(mid=.5, x3=1), "one nearly busy thread": dict(mid=1, x3=.85, gpu=.25)}
        runs = [(*r, False) for r in itertools.product(loads, konkrd.PROFILES, (24, 31))]
        for name, profile, room, boost in runs + [(name, "turbo", 24, True) for name in loads]:
            with self.subTest(load=name, profile=profile, room=room, boost=boost):
                cpu, gpu, moves = self.play(profile, room, boost=boost, **loads[name])
                target = konkrd.HEAT_TARGET_C[profile]
                self.assertLess(cpu, target + 9)
                self.assertLess(gpu, target + 6)
                self.assertLessEqual(moves, 6, "clocks keep moving in the last quarter of an hour")

    def test_an_easy_scene_gets_its_clocks_back_after_heavy_ones(self):
        heavy, none = (3, 1, 1), {"cpu": 0, "gpu": 0}
        for profile, room, within in (("balanced", 24, 300), ("turbo", 31, 500)):
            easy = (1, .7, .5)
            dev = Heated(room, *easy)
            with self.subTest(profile=profile), dev.running():
                d = dev.daemon(profile=profile)
                d.apply_profile()
                fan = konkrd.Fan(d.conf)

                def scene(seconds, busy):
                    dev.busy = busy
                    for _ in range(seconds):
                        now = dev.second()
                        fan.tick(profile, now, {})
                        d.heat.tick(profile, now)
                scene(1800, easy)
                self.assertEqual(d.heat.step, none)         # it needs no limit
                for n in range(9):
                    scene(120, heavy)
                    self.assertNotEqual(d.heat.step, none)
                    scene(300 if n < 8 else within, easy)
                self.assertEqual(d.heat.step, none)

    def test_it_makes_the_difference(self):
        light = dict(mid=.5, x3=1, gpu=1)
        self.assertGreater(self.play("balanced", 24, heat=False, **light)[0], self.play("balanced", 24, **light)[0] + 5)


class MainLoop(unittest.TestCase):
    """konkrd from its real start through its real loop."""

    def run_it(self, dev, tmp, temps, conf="/nonexistent"):
        def poll(*_):
            """One pass: a second goes by and the sensors move on."""
            dev.t += 1
            temp = next(temps, None)
            if temp is None:
                raise KeyboardInterrupt
            for n, name in enumerate(("cpu3-top-thermal", "cpu7-top-thermal", "gpuss-0-thermal")):
                dev.fs[f"/sys/class/thermal/thermal_zone{n}/type"] = name
                dev.fs[f"/sys/class/thermal/thermal_zone{n}/temp"] = str(int(temp * 1000))
            return []

        with contextlib.ExitStack() as stack:
            for name in ("GameBoost", "Leds", "Hotkeys", "TouchBoost", "MenuClicks", "signal", "ensure_gamepad_mode",
                         "ensure_sysbtn_map", "ensure_button_remap", "ensure_webhelper_vulkan", "pin_gpu_irqs", "record_wifi"):
                stack.enter_context(mock.patch.object(konkrd, name))
            for name, value in (("STATE", f"{tmp}/state.json"), ("CONF", conf), ("open_request_socket", lambda: None),
                                ("PROFILES_FILE", f"{tmp}/profiles.json"), ("STANDBY_FLAG", f"{tmp}/standby")):
                stack.enter_context(mock.patch.object(konkrd, name, value))
            konkrd.Hotkeys.return_value.poll.side_effect = poll
            konkrd.TouchBoost.return_value.active = False
            self.assertRaises(KeyboardInterrupt, konkrd.Daemon().run)

    def test_it_runs_the_fan_and_the_heat_limit(self):
        with Device().running() as dev, tempfile.TemporaryDirectory() as tmp:
            def temps():
                yield from [82.0] * 900
                self.limited, self.pwm = (dev.cpu_max("policy3"), dev.gpu()[1]), int(dev.fs["/fan/pwm1"])
                Path(tmp, "standby").touch()
                yield from [82.0] * 6
                dev.writes.clear()
                yield from [45.0] * 180
            self.run_it(dev, tmp, temps())
            self.assertEqual(self.limited, (2054400, 401))
            self.assertTrue(150 < self.pwm < 255, self.pwm)
            self.assertEqual([w for w in dev.writes if "max_freq" in w[0]], [], "clocks moved in standby")
            self.assertIn("heat_c", json.loads(Path(tmp, "profiles.json").read_text()))

    def test_the_limit_can_be_switched_off(self):
        with Device().running() as dev, tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp, "konkrd.conf")
            conf.write_text("[heat]\nlimit = no\n")
            self.run_it(dev, tmp, iter([92.0] * 60), str(conf))
            self.assertEqual(dev.cpu_max("policy3"), 2323200)
            self.assertGreater(int(dev.fs["/fan/pwm1"]), 178)          # 70 % and more


class TouchBoostInGames(unittest.TestCase):
    def floors(self, compatible, appid):
        with Device(compatible).running(appid) as dev, mock.patch.object(konkrd, "touchscreens", list):
            touch = konkrd.TouchBoost()
            touch.tick(False)
            touch.last_touch = dev.t
            touch.tick(False)
            return int(dev.fs[f"{CPUFREQ}/policy3/scaling_min_freq"])

    def test_menus_are_boosted_and_touch_games_are_not(self):
        self.assertGreater(self.floors(THOR, 0), 1700000)
        self.assertEqual(self.floors(THOR, 5), 499200)
        self.assertGreater(self.floors(ODIN2, 5), 1700000)

    def test_the_pad_is_only_read_where_it_can_click(self):
        for there, watched in (({konkrd.DECK_HID, konkrd.RUMBLE_HID}, ["/dev/pad"]), ({konkrd.DECK_HID}, [])):
            clicks, seen = object.__new__(konkrd.MenuClicks), []
            clicks.watch = seen.append
            with mock.patch.object(konkrd, "find_hidraw", lambda hid: "/dev/pad" if hid in there else None), \
                 mock.patch.object(konkrd.time, "sleep", side_effect=KeyboardInterrupt):
                self.assertRaises(KeyboardInterrupt, clicks.run)
            self.assertEqual(seen, watched)

    def test_a_floor_left_by_a_killed_konkrd_is_lowered(self):
        with Device().running() as dev, mock.patch.object(konkrd, "touchscreens", list):
            dev.fs[f"{CPUFREQ}/policy3/scaling_min_freq"] = "1785600"
            konkrd.TouchBoost().tick(False)
            self.assertEqual(dev.fs[f"{CPUFREQ}/policy3/scaling_min_freq"], "499200")


class BacklightDaemon(unittest.TestCase):
    """thor-backlightd looks at the panels ten times a second."""

    def setUp(self):
        self.mod = load("thor_backlightd", ROOT / "dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/thor-backlightd")
        self.comms = {f"/proc/{n}/comm": f"task{n}" for n in range(1, 301)}
        self.now, self.reads, self.steam = 100.0, 0, []
        for p in (mock.patch.object(self.mod, "rd", self.rd), mock.patch("glob.glob", lambda *_: sorted(self.comms)),
                  mock.patch.object(self.mod.time, "monotonic", lambda: self.now)):
            p.start()
            self.addCleanup(p.stop)
        self.d = d = object.__new__(self.mod.Daemon)
        d.lock, d.next_look, d.steam_max = contextlib.nullcontext(), 0.0, 255
        d.write_steam_file = self.steam.append
        d.top = types.SimpleNamespace(level=100, last=100, max=1000)
        d.top.read = lambda: d.top.level

    def rd(self, path, default=""):
        self.reads += path in self.comms
        return self.comms.get(path, default)

    def passes(self, seconds):
        self.reads = 0
        for _ in range(seconds * 10):
            self.now += 0.1
            self.d.follow_top()
        return self.reads

    def test_an_unchanged_level_reads_no_process_names(self):
        self.comms["/proc/300/comm"] = "gamescope-wl"
        self.assertEqual(self.passes(60), 0)

    def test_game_mode_takes_the_top_level_as_steams(self):
        self.comms["/proc/300/comm"] = "gamescope-wl"
        self.d.top.level = 500
        self.passes(1)
        self.assertEqual((self.steam, self.d.top.last), ([128], 500))
        self.d.top.level = 200
        self.assertEqual(self.passes(1), 1)       # the gamescope found before, not every process
        self.assertEqual(self.steam, [128, 51])
        del self.comms["/proc/300/comm"]
        self.assertFalse(self.mod.game_mode())

    def test_desktop_mode_leaves_it_and_searches_now_and_then(self):
        self.d.top.level = 500
        self.assertLessEqual(self.passes(60), 31 * 300)
        self.assertEqual((self.steam, self.d.top.last), ([], 100))
        self.comms["/proc/301/comm"] = "gamescope-wl"         # back to Game Mode
        self.passes(3)
        self.assertEqual(self.steam, [128])


class BacklightDaemonRuns(unittest.TestCase):
    """thor-backlightd from its real start through its real loop."""

    def test_the_slider_moves_the_bottom_panel(self):
        mod = load("thor_backlightd", ROOT / "dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/thor-backlightd")
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            for name in ("top", "bottom"):
                Path(tmp, name).mkdir()
                for f, v in (("brightness", 100), ("max_brightness", 1000), ("bl_power", 0), ("actual_brightness", 100)):
                    Path(tmp, name, f).write_text(f"{v}\n")
            passes = []

            def sleep(_):
                passes.append(1)
                if len(passes) == 3:                    # gamescope, from Steam's slider
                    Path(tmp, "top/brightness").write_text("500\n")
                    Path(tmp, "top/actual_brightness").write_text("500\n")
                if len(passes) > 6:
                    raise KeyboardInterrupt
            for name, value in (("TOP", f"{tmp}/top"), ("BOTTOM", f"{tmp}/bottom"), ("RUN_DIR", f"{tmp}/run"), ("STATE", f"{tmp}/state.json"),
                                ("STEAM_FILE", f"{tmp}/run/steam"), ("SOCKET", f"{tmp}/run/sock"), ("game_mode", lambda: True),
                                ("subprocess", mock.Mock()), ("mounted", lambda _p: False), ("notify_ready", lambda: None)):
                stack.enter_context(mock.patch.object(mod, name, value))
            stack.enter_context(mock.patch.object(mod.time, "sleep", sleep))
            stack.enter_context(mock.patch.object(mod.threading, "Thread"))
            self.assertRaises(KeyboardInterrupt, mod.Daemon().run)
            self.assertGreater(int(Path(tmp, "bottom/brightness").read_text()), 500)
            Path(tmp, "comm").write_bytes("Prüfung é".encode()[:-1])        # the kernel cuts names after 15 bytes
            self.assertTrue(mod.rd(f"{tmp}/comm"))


class AudioWatcher(unittest.TestCase):
    """sm8550-audio-pipewire --watch with a stand-in for pactl, on a German system."""
    SCRIPT = ROOT / "steamos-overlay/usr/lib/steamos/sm8550-audio-pipewire"
    PACTL = """#!/bin/bash
echo "$*" >>"$FAKE/calls"
[[ $LC_ALL == C ]] || german="s/Event/Ereignis/; s/on sink/auf Ziel/; s/Mute: no/Stumm: nein/; s/Volume/Lautstärke/"
case "$*" in
  "list short cards") echo "42 alsa_card.platform-sound alsa" ;;
  "list short sinks") echo "52 alsa_output.platform-sound.pro-output-0 PipeWire" ;;
  get-default-sink) echo alsa_output.platform-sound.pro-output-0 ;;
  get-sink-volume*) echo "Volume: front-left: 1 / $(cat "$FAKE/volume") / -9 dB" ;;
  get-sink-mute*) echo "Mute: no" ;;
  subscribe) exec sed -u "$german" "$FAKE/events" ;;
esac | sed -u "$german"
"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "bin").mkdir()
        for name, text in (("pactl", self.PACTL), ("amixer", "#!/bin/sh\n")):
            (self.dir / "bin" / name).write_text(text)
            (self.dir / "bin" / name).chmod(0o755)
        (self.dir / "volume").write_text("25%")
        os.mkfifo(self.dir / "events")
        self.plug = self.dir / "drm/card0-DP-1/status"
        self.plug.parent.mkdir(parents=True)
        self.plug.write_text("disconnected\n")
        script = self.SCRIPT.read_text().replace("/sys/class/drm", str(self.dir / "drm"))
        self.assertIn('export PATH="', script)
        (self.dir / "watch").write_text(script.replace('export PATH="', f'export PATH="{self.dir}/bin:'))

    def saved(self):
        return "".join(f.read_text() for f in (self.dir / "state/steamos-arm/volume").glob("*") if f.suffix != ".tmp")

    def wait(self, done, what):
        end = time.monotonic() + 10
        while not done():
            self.assertLess(time.monotonic(), end, what)
            time.sleep(0.05)

    def test_it_is_told_about_the_volume_and_looks_at_the_plug(self):
        log = open(self.dir / "log", "w")
        self.addCleanup(log.close)
        alive, held = os.pipe()             # ends when the last of its processes has
        watcher = subprocess.Popen(["bash", str(self.dir / "watch"), "--watch"], stdout=log, stderr=log,
                                   start_new_session=True, pass_fds=(held,),
                                   env={**os.environ, "FAKE": str(self.dir), "HOME": str(self.dir),
                                        "XDG_STATE_HOME": str(self.dir / "state"), "LC_ALL": "de_DE.UTF-8"})
        os.close(held)
        self.addCleanup(os.close, alive)
        self.addCleanup(os.read, alive, 1)
        self.addCleanup(watcher.wait)
        self.addCleanup(os.killpg, watcher.pid, signal.SIGKILL)
        self.wait(lambda: self.saved() == "25% no\n", "the volume at the start")
        calls = (self.dir / "calls").read_text()
        time.sleep(2.5)
        self.assertEqual((self.dir / "calls").read_text(), calls, "it asked although nothing had changed")
        with open(self.dir / "events", "w") as events:
            print("Event 'new' on sink-input #7", file=events, flush=True)          # a sound, not the volume
            time.sleep(0.8)
            self.assertEqual((self.dir / "calls").read_text(), calls)
            for volume in ("30%", "36%", "43%"):
                (self.dir / "volume").write_text(volume)
                print("Event 'change' on sink #52", file=events, flush=True)
            self.wait(lambda: self.saved() == "43% no\n", "the volume after a change")
            self.assertEqual((self.dir / "calls").read_text().count("get-sink-volume"), 2)
            self.plug.write_text("connected\n")
            self.wait(lambda: "DP flip off -> on" in (self.dir / "log").read_text(), "the plug")


class KeptGameSettings(unittest.TestCase):
    """A game kept with Turbo on the bottom screen's dashboard."""

    def setUp(self):
        self.mod = load("dashboard", ROOT / "dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/dashboard")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.konkrd, self.away, self.rate = {"profile": "balanced", "fan": {"mode": "auto"}}, 0, 0
        self.config = {**self.mod.DEFAULT_CONFIG, "per_game": {"5": {"profile": "turbo", "fan_mode": "auto", "fan_fixed": 50}}}
        for name, value in (("CONFIG_DIR", Path(tmp.name)), ("BEFORE_GAME", Path(tmp.name, "before-game.json")),
                            ("konkrd", self.request), ("konkrd_state", lambda: {"profile": self.konkrd["profile"], "fan_mode": "auto", "fan_fixed": 50}),
                            ("refresh_state", lambda: {"rates": [60, 120], "choice": self.rate}),
                            ("set_refresh", lambda hz: setattr(self, "rate", hz)),
                            ("load_config", lambda: self.config), ("log", lambda *_: None)):
            p = mock.patch.object(self.mod, name, value)
            p.start()
            self.addCleanup(p.stop)

    def request(self, action):
        if self.away:
            self.away -= 1
            return False
        if action.startswith("profile-"):
            self.konkrd["profile"] = action.split("-", 1)[1]
        return True

    def session(self, *front):
        """The dashboard's watcher with these games in front, poll by poll,
        until the device goes off. Returns the profile found at each poll."""
        found, front = [], list(front)

        def poll():
            found.append(self.konkrd["profile"])
            self.mod.STEAM_PROPS["refresh"] = self.rate
            if not front:
                raise KeyboardInterrupt         # (watch() goes on after any Exception)
            game = front.pop(0)
            if isinstance(game, tuple):         # and konkrd is away for so many requests
                game, self.away = game
            return game

        games = self.mod.Games()
        games.companions, games.poll = lambda *_: None, poll
        with mock.patch.object(self.mod.time, "sleep", lambda *_: None), self.assertRaises(KeyboardInterrupt):
            games.watch()
        return found

    def test_leaving_the_game_puts_the_profile_back(self):
        self.assertEqual(self.session(5, 5, 0, 0), ["balanced", "turbo", "turbo", "balanced", "balanced"])

    def test_so_does_the_next_start_after_switching_off_in_it(self):
        self.assertEqual(self.session(5, 5)[-1], "turbo")
        self.assertEqual(self.session(0, 0, 7, 7), ["turbo", *["balanced"] * 4])

    def test_a_restart_during_the_game_keeps_its_settings(self):
        self.session(5)
        self.assertEqual(self.session(5, 5, 5, 0), ["turbo"] * 4 + ["balanced"])
        self.assertEqual(self.session(0), ["balanced"] * 2)

    def test_what_was_picked_later_stays(self):
        self.session(5, 5)
        self.session(0)
        self.konkrd["profile"] = "silent"
        self.assertEqual(self.session(0)[-1], "silent")
        asked = []
        with mock.patch.object(self.mod, "konkrd", lambda a: asked.append(a) or self.request(a)):
            self.session(5, 5, 5)
        self.assertEqual(asked.count("profile-turbo"), 1)       # not over what is changed in the game

    def test_from_one_kept_game_to_another(self):
        self.config["per_game"]["7"] = {"profile": "silent", "fan_mode": "auto", "fan_fixed": 50}
        self.assertEqual(self.session(5, 7, 0), ["balanced", "turbo", "silent", "balanced"])

    def test_it_waits_for_a_konkrd_that_is_starting(self):
        self.session(5)
        self.assertEqual(self.session((0, 4), 0, 0, 0), ["turbo"] * 3 + ["balanced"] * 2)      # (told twice each time)
        self.assertFalse(self.mod.BEFORE_GAME.exists())
        self.assertEqual(self.session(5, (0, 2), 7, 7), ["balanced", "turbo", "turbo", "balanced", "balanced"])
        self.assertEqual(self.session(5, (0, 2), 5, 5, 0, 0), ["balanced"] + ["turbo"] * 4 + ["balanced"] * 2)

    def test_the_refresh_rate_goes_back_too_unless_it_was_another_session(self):
        self.config["per_game"]["5"]["refresh"] = 120
        self.rate = 60
        self.session(5, 5)
        self.assertEqual(self.rate, 120)
        self.session(5, 0, 0)                                   # only this service started again
        self.assertEqual(self.rate, 60)
        self.session(5, 5)
        self.session(0)                                         # ... and the game ended meanwhile
        self.assertEqual(self.rate, 60)
        self.session(5, 5)
        self.rate = 0                                           # a new gamescope
        self.session(0, 0)
        self.assertEqual((self.rate, self.konkrd["profile"]), (0, "balanced"))

    def test_and_only_once_however_long_konkrd_is_away(self):
        self.config["per_game"]["5"]["refresh"] = 120
        self.rate = 60
        with mock.patch.object(self.mod, "set_refresh", side_effect=self.mod.set_refresh) as put:
            self.session(5, (0, 99), 0, 0, 0)
        self.assertEqual([c.args for c in put.call_args_list], [(120,), (60,)])

    def test_also_when_the_game_is_back_before_konkrd(self):
        self.config["per_game"]["5"]["refresh"] = 120
        self.rate = 60
        self.session(5, (0, 2), 5, 5, 0, 0)
        self.assertEqual((self.rate, self.konkrd["profile"]), (60, "balanced"))
        self.session(5, 5)
        self.rate = 0                                           # a new gamescope
        self.session((0, 2), 5)
        self.assertEqual(self.rate, 120)
        self.session(5, 0)                                      # (and this service started again in between)
        self.assertEqual((self.rate, self.konkrd["profile"]), (0, "balanced"))

    def test_names_that_are_not_utf_8(self):
        # The kernel cuts a process's name after 15 bytes, also in the middle of a
        # character. The search for Steam reads them all, as does that for an app's.
        odd = subprocess.Popen([sys.executable, "-c", "import ctypes, time; ctypes.CDLL(None).prctl(15, b'\\xe4', 0, 0, 0); "
                                "print(flush=True); time.sleep(60)"], stdout=subprocess.PIPE)
        self.addCleanup(odd.stdout.close)
        self.addCleanup(odd.wait)
        self.addCleanup(odd.kill)
        odd.stdout.readline()
        self.assertEqual(self.mod.rd(f"/proc/{odd.pid}/comm"), "\ufffd")
        self.assertIn(odd.pid, self.mod.descendants(os.getpid()))
        self.assertEqual(self.mod.run("printf", r"\344pp"), "\ufffdpp")        # a window's title


class BottomScreen(unittest.TestCase):
    """The bottom screen waits for news instead of asking, and its panel can
    really go off."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir, self.ran, self.now = Path(tmp.name), [], None
        env = {"HOME": tmp.name, "XDG_RUNTIME_DIR": tmp.name, "GAMESCOPE_WAYLAND_DISPLAY": "gamescope-1"}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.mod = load("dashboard", ROOT / "dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/dashboard")
        self.config = dict(self.mod.DEFAULT_CONFIG)
        for name, value in (("run", lambda *cmd, **_: self.ran.append(cmd) or ""), ("log", lambda *_: None),
                            ("load_config", lambda: self.config), ("show_dashboard", lambda: None),
                            ("dual_backlight", lambda req=None: self.ran.append(req))):
            p = mock.patch.object(self.mod, name, value)
            p.start()
            self.addCleanup(p.stop)

    def waiting(self, read, seen):
        """A page that waits for news: the list its answer arrives in."""
        got = []
        page = threading.Thread(target=lambda: got.append(self.mod.CHANGES.answer(seen, read)), daemon=True)
        page.start()
        time.sleep(0.1)
        self.assertEqual(got, [], "answered although nothing had changed")
        return page, got

    def api(self):
        """Asks the backend over HTTP, as the pages do."""
        server = self.mod.ThreadingHTTPServer(("127.0.0.1", 0), self.mod.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def ask(path, body=None):
            c = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            c.request("GET" if body is None else "POST", path, json.dumps(body or {}), {"X-Token": self.mod.TOKEN})
            with contextlib.closing(c):
                return json.loads(c.getresponse().read())
        return ask

    def test_the_pages_requests_wait_for_news(self):
        ask = self.api()
        for path, change, said in (("/nav", lambda: self.mod.NAV.show("dash"), lambda a: a["nav"]["page"] == "dash"),
                                   ("/keyboard", lambda: self.mod.KEYBOARD.set(True, True), lambda a: a["shown"])):
            got, tag = [], ask(path)["tag"]
            page = threading.Thread(target=lambda: got.append(ask(f"{path}?seen={tag}")), daemon=True)     # noqa: B023
            page.start()
            time.sleep(0.4)
            self.assertEqual(got, [], f"{path} answered although nothing had changed")
            change()
            page.join(2)
            self.assertEqual([said(a) for a in got], [True], path)

    def test_turn_off_and_on_again(self):
        ask = self.api()
        for on, told in ((False, ["1"]), (True, ["0"])):
            ask("/brightness", {"bottom_on": on})
            self.assertEqual((self.panel(), ask("/nav")["bottom_on"]), (told, on))

    def test_a_touch_reaches_it(self):
        fifo, woke = self.dir / "event", threading.Event()
        os.mkfifo(fifo)
        fd = os.open(fifo, os.O_RDWR)
        self.addCleanup(os.close, fd)
        with mock.patch.object(self.mod, "touch_event_nodes", lambda: [str(fifo)]), mock.patch.object(self.mod, "nudge_steam"), \
             mock.patch.object(self.mod.PANEL, "touched", woke.set):
            threading.Thread(target=self.mod.watch_touch_activity, daemon=True).start()
            os.write(fd, struct.pack("@qqHHi", 0, 0, 3, 0, 1))
            self.assertTrue(woke.wait(2))

    def test_the_game_in_front_is_seen(self):
        out = "GAMESCOPE_FOCUSED_APP(CARDINAL) = 5\nGAMESCOPE_DYNAMIC_REFRESH(CARDINAL) = 60\n"
        games, passes, real = self.mod.Games(), iter((None, None)), time.sleep

        def sleep(seconds):
            if seconds != 3:                # another thread's
                real(seconds)
            elif next(passes, 1):
                raise KeyboardInterrupt
        before = self.mod.CHANGES.gen
        with mock.patch.object(self.mod, "run", lambda *_a, **_k: out), mock.patch.object(self.mod.time, "sleep", sleep), \
             mock.patch.object(self.mod.PANEL, "idle") as idle:
            self.assertRaises(KeyboardInterrupt, games.watch)
        self.assertEqual((games.appid, self.mod.STEAM_PROPS["refresh"]), (5, 60))
        self.assertEqual([c.args for c in idle.call_args_list], [(5,), (5,)])
        self.assertGreater(self.mod.CHANGES.gen, before)

    def test_the_keyboard_window_hears_of_each_change(self):
        keyboard = self.mod.KEYBOARD
        tag = self.mod.CHANGES.answer(None, keyboard.state)["tag"]
        # the second one is a tap on another field: open already, other half
        for change, state in (((True, True), (True, "upper")), ((True, False), (True, "lower")),
                              ((False, None), (False, "lower"))):
            page, got = self.waiting(keyboard.state, tag)
            keyboard.set(*change)
            page.join(2)
            self.assertEqual([(a["shown"], a["dock"]) for a in got], [state])
            tag = got[0]["tag"]

    def test_a_change_gets_through_while_a_page_looks_what_runs(self):
        # what runs is behind a lock that an app start holds while it tells about a change
        state, stuck = {"page": "home"}, []

        def again():
            if not stuck:
                change = threading.Thread(target=self.mod.CHANGES.bump, daemon=True)
                change.start()
                change.join(3)
                stuck.append(change.is_alive())
            return 0.05

        with mock.patch.object(self.mod.Changes, "WAIT_S", 0.3):
            tag = self.mod.CHANGES.answer(None, lambda: state)["tag"]
            self.mod.CHANGES.answer(tag, lambda: state, again)
        self.assertEqual(stuck, [False])

    def test_the_page_hears_that_no_app_covers_it_any_more(self):
        # it got no stats meanwhile, and would only ask again after 15 s in a game
        def shown():
            return {"shown": self.mod.Handler.nav()["shown"]}
        self.mod.set_base_window(None)
        first = self.mod.CHANGES.answer(None, shown)
        self.assertFalse(first["shown"])
        page, got = self.waiting(shown, first["tag"])
        self.mod.set_base_window("0x1", dashboard=True)
        page.join(2)
        self.assertEqual([a["shown"] for a in got], [True])

    def test_starting_an_app_that_runs_brings_it_to_the_front(self):
        # the button for the game guide always says "start"; this froze the whole screen
        app = subprocess.Popen(["sleep", "30"])
        self.addCleanup(app.wait)
        self.addCleanup(app.kill)
        self.mod.APPS.procs["web:guide"] = app
        done = []
        with mock.patch.object(self.mod, "toplevel_windows", lambda: [("0x20", "Game Guide")]), \
             mock.patch.object(self.mod, "window_pid", lambda wid: app.pid):
            tap = threading.Thread(target=lambda: done.append(self.mod.APPS.launch("web:guide")), daemon=True)
            tap.start()
            tap.join(3)
        self.assertEqual(done, [True])
        self.assertEqual(self.mod.NAV.state()["front"], "web:guide")

    def test_the_frame_rate_stays_until_the_next_one_is_overdue(self):
        reader = object.__new__(self.mod.FpsReader)     # gamescope tells it every 300 frames
        for fps, age, shown in ((60.0, 5.2, 60), (60.0, 8, None), (30.0, 10.4, 30), (120.0, 2.7, 120),
                                (120.0, 4, None), (5.0, 21, None)):
            reader.fps, reader.at = fps, time.monotonic() - age
            self.assertEqual(reader.get(), shown, f"{fps} fps, {age} s old")

    def test_the_play_log_counts_all_the_time_between_two_readings(self):
        qml = ROOT / "dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/qml"
        [longest] = re.findall(r"n\.power_w\) \* Math\.min\((\d+), \(now - lastSample\)", (qml / "DashPage.qml").read_text())
        [(apart, when)] = re.findall(r"interval: (\d+); running: ([^;]+);[^\n]*pollStateLight", (qml / "Main.qml").read_text())
        self.assertGreater(1000 * int(longest), int(apart))
        self.assertIn("root.gameId", when, "it would stop with the bottom screen off")

    def test_a_page_asks_again_when_nothing_happens_for_long(self):
        state = {"page": "home"}
        tag = self.mod.CHANGES.answer(None, lambda: state)["tag"]
        with mock.patch.object(self.mod.Changes, "WAIT_S", 0.3):
            page, got = self.waiting(lambda: state, tag)
            page.join(2)
        self.assertEqual(got, [{"page": "home", "tag": tag}])

    def test_a_change_while_the_answer_is_made_is_not_missed(self):
        state = {"page": "home"}
        tag = self.mod.CHANGES.answer(None, lambda: state)["tag"]

        def read():
            old = dict(state)
            if state["page"] == "home":         # the AYN button, just after the page was read
                state["page"] = "dash"
                self.mod.CHANGES.bump()
            return old

        start = time.monotonic()
        self.assertEqual(self.mod.CHANGES.answer(tag, read)["page"], "dash")
        self.assertLess(time.monotonic() - start, 1)

    def test_the_ayn_button_is_seen_without_looking_for_it(self):
        pressed = threading.Semaphore(0)
        self.mod.PANEL.set(False)
        with mock.patch.object(self.mod.NAV, "toggle_dash", pressed.release), \
                mock.patch.object(self.mod.time, "sleep", side_effect=time.sleep) as sleep:
            threading.Thread(target=self.mod.watch_home_gesture, daemon=True).start()
            time.sleep(0.5)
            self.assertLess(len([c for c in sleep.call_args_list if c.args[0] < 0.2]), 3)
            button = self.dir / "bottom-screen.dash"
            for _ in range(2):              # the first time there is no such file yet
                button.touch()
                self.assertTrue(pressed.acquire(timeout=2))
                made = button.stat().st_mtime
                os.utime(button, (made + 0.01, made + 0.01))    # konkrd sets the time of what it has made: one press
                self.assertFalse(pressed.acquire(timeout=0.2))
        self.assertEqual(self.ran[-1], {"op": "set", "bottom_on": True})    # "Turn off" had put the light out
        self.assertEqual(self.panel(), ["1", "0"])

    def panel(self):
        """What the bottom gamescope was told since the last time."""
        told = [cmd[-1] for cmd in self.ran if isinstance(cmd, tuple) and cmd[0] == "gamescopectl"]
        self.ran.clear()
        return told

    def at(self, now, game=5, touch=None):
        """The game watcher's look at the panel at this second."""
        if touch is not None:
            self.mod.last_touch = touch
        with mock.patch.object(self.mod.time, "monotonic", lambda: now):
            self.mod.PANEL.idle(game)
        return self.panel()

    def touched(self, now):
        with mock.patch.object(self.mod.time, "monotonic", lambda: now):
            self.mod.PANEL.touched()

    def test_it_stays_on_unless_asked_for(self):
        self.assertEqual(self.at(9000, touch=100), [])

    def test_it_goes_off_in_a_game_until_touched(self):
        self.config["game_off_s"] = 30
        flag = self.dir / "bottom-screen.off"
        self.assertEqual(self.at(9000, game=0, touch=100), [])
        self.assertEqual(self.at(129), [])
        self.assertEqual(self.at(131), ["1"])
        self.assertEqual(flag.read_text(), "gamescope-1")       # konkr-sleep reads whose it is
        self.assertEqual(self.at(500), [])
        self.touched(501)
        self.assertEqual(self.panel(), ["0"])
        self.assertFalse(flag.exists())
        self.assertEqual(self.at(540, touch=501), ["1"])
        self.assertEqual(self.at(560, game=0), ["0"])           # the game ended

    def test_what_is_looked_at_stays_on(self):
        self.config["game_off_s"] = 30
        with mock.patch.object(self.mod.NAV, "page", "dash"):
            self.assertEqual(self.at(9000, touch=100), [])
        with mock.patch.object(self.mod.NAV, "front", "org.mozilla.firefox"):
            self.assertEqual(self.at(9000), [])
        self.assertEqual(self.at(9000), ["1"])
        with mock.patch.object(self.mod.time, "monotonic", lambda: 9010.0):
            self.mod.NAV.app_in_front("a.companion")
        self.assertEqual(self.panel(), ["0"])
        self.mod.NAV.front = None
        self.assertEqual((self.at(9035), self.at(9045)), ([], ["1"]))   # 30 s from then on

    def test_off_by_hand_lasts_until_touched(self):
        with mock.patch.object(self.mod.time, "monotonic", lambda: 100.0):
            self.mod.PANEL.set(False)
        self.assertEqual(self.panel(), ["1"])
        self.touched(100.2)                                     # the finger still on "Turn off"
        self.assertEqual(self.at(200, game=0), [])
        self.mod.NAV.app_in_front("a.companion")                # opened for a game, and closed with it
        self.mod.NAV.app_closed("a.companion")
        self.assertEqual(self.panel(), [])
        self.touched(300)
        self.assertEqual(self.ran, [("gamescopectl", "drm_sleep_internal_screen", "0"), {"op": "set", "bottom_on": True}])

    def test_an_app_that_opens_while_it_goes_off_is_seen(self):
        self.config["game_off_s"] = 30
        tell, app = self.mod.run, threading.Thread(target=self.mod.NAV.app_in_front, args=("an.app",))

        def slowly(*cmd, **_):
            if cmd[-1] == "1":
                app.start()
                time.sleep(0.1)
            return tell(*cmd)
        with mock.patch.object(self.mod, "run", slowly):
            self.assertEqual(self.at(9000, touch=100)[0], "1")
            app.join(2)
        self.assertFalse(self.mod.PANEL.off)

    def test_turned_off_before_a_restart(self):
        for light, desktop, told in ((None, False, []), ({"bottom_on": True}, False, []),
                                     ({"bottom_on": False}, True, []), ({"bottom_on": False}, False, ["1"])):
            with mock.patch.object(self.mod, "dual_backlight", lambda req=None: light), \
                 mock.patch.object(self.mod, "ThreadingHTTPServer", side_effect=KeyboardInterrupt), \
                 mock.patch.object(self.mod, "DESKTOP", desktop):
                self.assertRaises(KeyboardInterrupt, self.mod.main)
            self.assertEqual((self.panel(), self.mod.PANEL.off), (told, bool(told)), (light, desktop))
        self.mod.NAV.app_in_front("a.companion")
        self.assertEqual(self.ran, [])
        self.mod.PANEL.wake(asked=True)                         # the AYN button
        self.assertEqual(self.ran, [("gamescopectl", "drm_sleep_internal_screen", "0"), {"op": "set", "bottom_on": True}])

    def test_the_pages_have_room_for_every_app_id(self):
        # those of games added to Steam by hand are above 2^31
        for page in (ROOT / "dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/qml").rglob("*.qml"):
            self.assertNotRegex(page.read_text(), r"property int \w*([Aa]pp[Ii]d|[Gg]ameId)\b", page.name)

    def test_the_loadout_tiles_are_asked_for_when_something_moved(self):
        moved, asked = [(1,)], []
        with mock.patch.object(self.mod, "_hub_moved", lambda: moved[0]), \
             mock.patch.object(self.mod, "hub", lambda *a: asked.append(a) or {"apps": [{"n": len(asked)}]}):
            for now, move, home, n in ((1000, 1, True, 1), (1005, 1, True, 1), (1006, 1, False, 2),     # (its own page: always)
                                       (1010, 1, True, 2), (1015, 2, True, 3), (1610, 2, True, 3), (1616, 2, True, 4)):
                moved[0] = (move,)
                with mock.patch.object(self.mod.time, "monotonic", lambda: now):
                    self.assertEqual(self.mod.hub_status(home=home), {"apps": [{"n": n}]}, now)

    def test_an_installer_that_died_does_not_run_for_ever(self):
        def answer(state):
            return lambda *_: {"apps": [{"id": "retroarch", "job": {"state": state}}]}
        self.mod._hub_cache = (0.0, {})
        for now, hub, seen in ((1000, "running", "running"), (1029, "failed", "running"), (1031, "failed", "failed"),
                               (1100, "running", "failed"), (1700, "running", "running")):
            with mock.patch.object(self.mod.time, "monotonic", lambda: now), mock.patch.object(self.mod, "hub", answer(hub)):
                self.assertEqual(self.mod.hub_status(home=True)["apps"][0]["job"]["state"], seen, now)

    def test_waking_up_leaves_it_off(self):
        text = (ROOT / "sm8650-overlay/usr/lib/konkr/konkr-sleep").read_text()
        func = text[text.index("gamescope_screen() {"):]
        func = func[:func.index("\n}\n") + 3].replace("/run/user/$UID_STEAM", str(self.dir))
        for name in ("gamescope-0", "gamescope-1"):
            with socket.socket(socket.AF_UNIX) as s:
                s.bind(str(self.dir / name))
        (self.dir / "bottom-screen.off").write_text("gamescope-1")
        stubs = """UID_STEAM=1000; id() { echo steamos; }; flock() { return 1; }
timeout() { while [[ $1 != GAMESCOPE_WAYLAND_DISPLAY=* ]]; do shift; done; echo "${1#*=} $4" >&3; }
"""
        for to, told in (("1", ["gamescope-0 1", "gamescope-1 1"]), ("0", ["gamescope-0 0"])):
            out = subprocess.run(["bash", "-c", f"{stubs}{func}gamescope_screen {to} 3>&1"], capture_output=True, text=True)
            self.assertEqual((out.stdout.splitlines(), out.stderr), (told, ""))

    def test_steam_is_not_searched_for_every_time(self):
        steam = self.dir / "steam"
        shutil.copy(shutil.which("sleep"), steam)
        running = subprocess.Popen([steam, "60"], env={"DISPLAY": ":7"})
        self.addCleanup(running.wait)
        self.addCleanup(running.kill)
        with mock.patch.object(self.mod.os, "listdir", return_value=[str(running.pid)]) as search:
            end = time.monotonic() + 10     # its name and environment can't be read at once
            while self.mod.steam_display() != ":7" and time.monotonic() < end:
                time.sleep(0.01)
            search.reset_mock()
            self.assertEqual(self.mod.steam_display(), ":7")
            search.assert_not_called()
            running.kill()
            running.wait()
            self.assertEqual(self.mod.steam_display(), ":0")
            search.assert_called_once()


class LoadoutPanel(unittest.TestCase):
    """Zaviya Loadout's panel asks its engine three things all day, in games
    too. The engine only starts when it has something to do."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        decky = types.ModuleType("decky")
        decky.DECKY_USER_HOME = tmp.name
        for p in (mock.patch.dict(os.environ, {**env, "HOME": tmp.name}, clear=True),
                  mock.patch.dict(sys.modules, {"decky": decky})):
            p.start()
            self.addCleanup(p.stop)
        self.hub = load("hub", ROOT / "steamos-overlay/usr/lib/steamos-arm/hub/hub.py")
        self.hub.icon_for = lambda *_a, **_k: ""        # (it would download them)
        self.panel = load("loadout_panel", ROOT / "external-and-mods/Decky/common/loadout/main.py")
        self.app = self.hub.catalog()[0]["id"]
        with mock.patch.dict(sys.modules, {"hub": self.hub}):
            self.loadout = load("loadout_engine", ROOT / "steamos-overlay/usr/lib/steamos-arm/hub/loadout.py")

    def ask(self, question):
        """The panel's question: the reply, and whether the engine was started."""
        started = []

        def engine(command):
            started.append(command)
            return self.answers(command)
        with mock.patch.object(self.panel, "engine", engine):
            reply = asyncio.run(getattr(self.panel.Plugin(), question)())
        if not started:                 # then it has to be what the engine says
            self.assertEqual(reply, self.answers(question.replace("_", "-")))
        return reply, bool(started)

    def answers(self, command):
        return {"jobs": lambda: {"jobs": self.hub.jobs()}, "steam-pending": self.hub.steam_pending,
                "store-games": self.loadout.store_games}[command]()

    def test_shortcuts(self):
        proton = {"name": "A game", "exe": "/a.exe", "compat": "proton"}
        for engine, steam in (
                (False, None), (False, {}),
                (False, {"made": {self.app: 7, "custom:a": 8}, "custom": {"a": {**proton, "compat_done": True}}}),
                (True, {"owed": [self.app]}),
                (True, {"owed": ["custom:a"], "custom": {"a": proton}}),
                (True, {"made": {"custom:a": 8}, "custom": {"a": proton}}),
                (True, {"made": {self.app: 7}, "drop": [self.app]}),
                # left over from something that is gone: nothing can be done about it
                (False, {"owed": ["gone", "custom:gone"], "drop": ["gone"], "custom": {"a": proton}})):
            with self.subTest(steam=steam):
                self.hub.write_json(self.hub.STATE / "installed.json", {self.app: {}})
                if steam is not None:
                    self.hub.write_json(self.hub.STEAM_FILE, steam)
                reply, started = self.ask("steam_pending")
                self.assertEqual((started, any(reply.values())), (engine, engine))

    def test_jobs(self):
        now = time.time()
        self.assertEqual(self.ask("jobs"), ({"jobs": []}, False))
        for engine, listed, state, age in ((True, 1, "running", 1), (False, 1, "done", 60), (False, 0, "failed", 1500),
                                           (True, 0, "done", 4000)):
            with self.subTest(state=state, age=age):
                self.hub.write_json(self.hub.job_path("x"), {"id": "x", "app": self.app, "state": state,
                                                             "pid": os.getpid(), "updated": now - age})
                reply, started = self.ask("jobs")
                self.assertEqual((started, len(reply["jobs"])), (engine, listed))
        self.assertEqual(self.ask("jobs"), ({"jobs": []}, False))       # the old one was cleared away
        self.hub.job_path("x").write_text("")                           # cut off by a power loss
        self.assertEqual(self.ask("jobs"), ({"jobs": []}, False))

    def test_store_games(self):
        self.assertEqual(self.ask("store_games"), ({"heroic": False, "games": []}, False))
        self.loadout.HEROIC.mkdir(parents=True)
        self.assertTrue(self.ask("store_games")[1])

    def test_an_odd_file_is_the_engines_business(self):
        self.hub.write_json(self.hub.STEAM_FILE, [])
        with mock.patch.object(self.panel, "engine", return_value={"error": "x"}) as engine:
            self.assertEqual(asyncio.run(self.panel.Plugin().steam_pending()), {"error": "x"})
        engine.assert_called_once_with("steam-pending")

    def test_updates_bring_it_to_devices_that_still_have_it(self):
        fixes = load("decky_plugin_fixes", ROOT / "steamos-overlay/usr/lib/steamos-arm/decky-plugin-fixes")
        plugins, bundle = self.hub.HOME / "plugins", ROOT / "external-and-mods/Decky/common/loadout"
        want = json.loads((bundle / "package.json").read_text())["version"]
        self.assertEqual(json.loads((bundle / "plugin.json").read_text())["version"], want)
        for name, value in (("PLUGINS", str(plugins)), ("BUNDLED", str(self.hub.HOME / "none")), ("LOADOUT", str(bundle)),
                            ("STATE", str(self.hub.HOME / "state/bundled.json")), ("subprocess", mock.Mock())):
            p = mock.patch.object(fixes, name, value)
            p.start()
            self.addCleanup(p.stop)
        plugins.mkdir()
        self.assertEqual(fixes.install_bundled(), [])                   # taken out in Decky: stays out
        for old in ("emulator-hub", "loadout"):                         # its earlier name too
            with self.subTest(old):
                (plugins / old).mkdir()
                (plugins / old / "package.json").write_text('{"version": "2.0.0"}')
                self.assertEqual(fixes.install_bundled(), [f"loadout {want}"])
                self.assertEqual([p.name for p in plugins.iterdir()], ["loadout"])
                self.assertEqual((plugins / "loadout/main.py").read_text(), (bundle / "main.py").read_text())
                self.assertEqual(fixes.install_bundled(), [])
                shutil.rmtree(plugins / "loadout")
                self.assertEqual(fixes.install_bundled(), [])
                os.unlink(fixes.STATE)


class SavedSettings(unittest.TestCase):
    def test_a_button_press_keeps_a_tdp_steam_has_just_saved(self):
        with tempfile.TemporaryDirectory() as tmp, Device().running() as dev, \
             mock.patch.object(konkrd, "STATE_DIR", tmp), mock.patch.object(konkrd, "STATE", f"{tmp}/state.json"):
            d = dev.daemon()
            konkrd.save_state(d.st)
            konkrd.save_state({**d.st, "tdp": 8})            # steamos-arm-power, before konkrd has re-read it
            d.action("profile-silent")
            saved = json.loads(Path(tmp, "state.json").read_text())
            self.assertEqual((saved["profile"], saved["tdp"]), ("silent", 8))
            konkrd.save_state({**saved, "tdp": 9})
            d.set_rgb("rgb-set:static:00ff00:10")
            self.assertEqual(json.loads(Path(tmp, "state.json").read_text())["tdp"], 9)


class RefreshRate(unittest.TestCase):
    def rates(self, compatible, switched_on):
        with tempfile.TemporaryDirectory() as tmp:
            compat, flag = Path(tmp, "compatible"), Path(tmp, "high-refresh")
            compat.write_bytes(compatible.encode() + b"\0")
            if switched_on:
                flag.touch()
            with mock.patch.object(panel_modes, "COMPATIBLE", str(compat)), mock.patch.object(panel_modes, "HIGH_REFRESH", str(flag)):
                return panel_modes.allowed([60, 120])

    def test_the_thor_starts_at_60(self):
        self.assertEqual(self.rates(THOR, False), [60])
        self.assertEqual(self.rates(THOR, True), [60, 120])

    def test_the_list_of_panels_has_only_those(self):
        # --max, --rates and --json all come from this list
        modes = [types.SimpleNamespace(hdisplay=1080, vdisplay=1920, vrefresh=hz, type=0) for hz in (120, 60)]
        drm = mock.MagicMock()
        drm.drmModeGetResources.return_value.contents = types.SimpleNamespace(count_connectors=1, connectors=[7])
        drm.drmModeGetConnector.return_value.contents = types.SimpleNamespace(
            connector_type=16, connector_type_id=2, connection=1, count_modes=2, modes=modes, count_props=0)
        with mock.patch("ctypes.CDLL", return_value=drm), mock.patch("glob.glob", return_value=["/dev/null"]), \
             mock.patch.object(panel_modes, "allowed", lambda rates: rates[:1]):
            self.assertEqual(panel_modes.panels(), [("DSI-2", 1080, 1920, "none", [60])])

    def test_others_keep_every_rate(self):
        for compatible in (THOR_LITE, ODIN2):
            self.assertEqual(self.rates(compatible, False), [60, 120])
        with mock.patch.object(panel_modes, "COMPATIBLE", "/nonexistent"):
            self.assertEqual(panel_modes.allowed([60, 120]), [60, 120])
        with mock.patch.object(panel_modes, "HIGH_REFRESH", "/nonexistent"), tempfile.NamedTemporaryFile() as compatible, \
             mock.patch.object(panel_modes, "COMPATIBLE", compatible.name):
            compatible.write(THOR.encode() + b"\0")
            compatible.flush()
            self.assertEqual(panel_modes.allowed([90, 120]), [90, 120])     # never none at all

    def test_the_session_passes_it_to_gamescope(self):
        src = SESSION.read_text()
        start = src.index('case "$DEVICE_MODEL" in')
        case = src[start:src.index("\nesac", start) + 5]
        # (the last one: "Hold games to the screen" is off, its file exists)
        for model, hz, want, free in (("AYN Thor", 60, "60 1", "/none"), ("AYN Thor", 120, "120 1", "/none"),
                                      ("AYN Thor Lite", 120, "- -", "/none"), ("AYN Odin2 Portal", 120, "- -", "/none"),
                                      ("AYN Thor", 60, "60 -", "/")):
            out = subprocess.run(["bash", "-euc", case + '\necho "${GAMESCOPE_MAX_REFRESH:--} ${GAMESCOPE_LIMIT_TO_REFRESH:--}"'],
                                 env={"PATH": os.environ["PATH"], "DEVICE_MODEL": model, "MAX_HZ": str(hz), "FREE_FRAMES": free},
                                 capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(out, want, (model, free))
        gamescope = ROOT / "external-and-mods/gamescope/src"
        for name, file in (("GAMESCOPE_MAX_REFRESH", "Backends/DRMBackend.cpp"), ("GAMESCOPE_LIMIT_TO_REFRESH", "steamcompmgr.cpp")):
            self.assertIn(f'getenv( "{name}" )', (gamescope / file).read_text())


class ZaviyaControl(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with mock.patch.dict(sys.modules, {"decky": types.ModuleType("decky")}):
            cls.main = load("konkr_control", CONTROL / "main.py")

    def test_its_spare_copy_of_the_curves_is_konkrds(self):
        curves = {n: [[t, round(pwm / 2.55)] for t, pwm in c] for n, c in konkrd.FAN_CURVES.items()}
        self.assertEqual(self.main.BUILTIN_CURVES, curves)

    def test_it_reads_what_konkrd_publishes(self):
        for compatible, thor in ((THOR, True), (THOR_LITE, False)):
            with tempfile.TemporaryDirectory() as tmp, Device(compatible).running() as dev, \
                 mock.patch.object(konkrd, "PROFILES_FILE", f"{tmp}/run/profiles.json"), \
                 mock.patch.object(self.main, "PROFILES_FILE", f"{tmp}/run/profiles.json"):
                self.assertEqual(self.main.profile_info(), {})
                konkrd.publish_profiles(dev.daemon().heat.enabled)
                info = self.main.profile_info()
                self.assertEqual(info["curves"]["balanced"][1], [65, 45] if thor else [72, 30])
                self.assertEqual(info.get("cpu_mhz"), {"silent": 1843, "balanced": 2476} if thor else None)
                self.assertEqual(info.get("heat_c"), konkrd.HEAT_TARGET_C if thor else None)

    def test_the_page_gets_them_on_the_thor(self):
        info = {"curves": {"balanced": [[1, 2]]}, "heat_c": {"silent": 68}}
        for compatible, thor in ((THOR, True), (THOR_LITE, False)):
            with mock.patch.object(self.main, "rd", lambda p, d="": compatible if p.endswith("compatible") else d), \
                 mock.patch.object(self.main, "profile_info", lambda: info), mock.patch.object(self.main, "system_info", dict):
                state = asyncio.run(self.main.Plugin().get_state())
            self.assertEqual((state["has_high_refresh"], state["builtin_curves"], state["profile_info"]["heat_c"]),
                             (thor, info["curves"], info["heat_c"]))
        self.assertEqual(self.main.PROFILES_FILE, konkrd.PROFILES_FILE)

    def test_the_screen_switches(self):
        source = (CONTROL / "dist/index.js").read_text()
        for part in ("st.has_high_refresh ? section(", "onChange: (v) => setHighRefresh(v)", "onChange: (v) => setFreeFrames(!v)"):
            self.assertIn(part, source)
        for name, setter in (("HIGH_REFRESH", "set_high_refresh"), ("FREE_FRAMES", "set_free_frames")):
            with tempfile.TemporaryDirectory() as tmp:
                flag = os.path.join(tmp, "konkrd", "flag")
                with mock.patch.object(self.main, name, flag):
                    switch = getattr(self.main.Plugin(), setter)
                    self.assertTrue(asyncio.run(switch(on=True)))
                    self.assertTrue(os.path.exists(flag))
                    self.assertFalse(asyncio.run(switch(on=False)))
                    self.assertFalse(asyncio.run(switch(on=False)))
            self.assertIn(f'callable("{setter}")', source)
        self.assertEqual(self.main.HIGH_REFRESH, panel_modes.HIGH_REFRESH)
        self.assertIn(f"${{FREE_FRAMES:-{self.main.FREE_FRAMES}}}", SESSION.read_text())


if __name__ == "__main__":
    unittest.main()
