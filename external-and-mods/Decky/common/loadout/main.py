#!/usr/bin/env python3
"""Decky backend: Loadout.

A thin front for the Loadout engine (loadout.py on top of hub.py), which does
the work as this user (no root: AppImages and app folders go to
~/Applications, Flatpaks are user installs). Jobs run in the engine's own
processes, so closing the store mid-install changes nothing.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import time

import decky

ENGINE = "/usr/lib/steamos-arm/hub/loadout.py"


def engine(*args: str, timeout: int = 60) -> dict:
    env = dict(os.environ)
    # Decky's bundled Python sets these for itself; the engine uses the system one.
    for k in ("LD_LIBRARY_PATH", "PYTHONHOME", "PYTHONPATH"):
        env.pop(k, None)
    env["HOME"] = decky.DECKY_USER_HOME
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        r = subprocess.run(["/usr/bin/python3", ENGINE, *args], capture_output=True, text=True,
                           timeout=timeout, env=env)
        return json.loads(r.stdout or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return {"error": str(exc)}


# The panel asks these three all day, in games too: 33 times a minute. Nearly
# always there is nothing to do and the engine's own files say so, so it is
# only started when there is. (Starting it takes 0.1 s of processor time on a
# PC, more on a handheld.)
def engine_if_needed(command: str) -> dict:
    try:
        reply = idle_reply(command)
    except (AttributeError, KeyError, TypeError):
        reply = None            # not what this expects in a file: the engine's business
    return engine(command) if reply is None else reply


def idle_reply(command: str) -> dict | None:
    """What the engine would answer, None when it has something to do: the
    rules of jobs() and steam_pending() in hub.py, store_games() in loadout.py."""
    home = decky.DECKY_USER_HOME
    state = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(home, ".local/state")), "steamos-arm/hub")
    if command == "store-games":
        return None if os.path.isdir(os.path.join(home, ".config/heroic")) else {"heroic": False, "games": []}
    if command == "jobs":
        folder, recent = os.path.join(state, "jobs"), []
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            job = read_state(os.path.join(folder, name)) if name.endswith(".json") else {}
            if not job:
                continue
            age = time.time() - job.get("updated", 0)
            if job["state"] == "running" or age > 3600:
                return None     # it checks that the job is alive, and clears old ones away
            if age < 600:
                recent.append(job)
        return {"jobs": recent}
    if command == "steam-pending":
        steam = read_state(os.path.join(state, "steam.json"))
        made, custom, owed = steam.get("made", {}), steam.get("custom", {}), steam.get("owed", [])
        installed = read_state(os.path.join(state, "installed.json")) if owed else {}
        if any(app in installed or app.startswith("custom:") and app[7:] in custom for app in owed) \
                or any(app in made for app in steam.get("drop", [])) \
                or any(game.get("compat") and not game.get("compat_done") and f"custom:{key}" in made
                       for key, game in custom.items()):
            return None
        return {"add": [], "compat": [], "remove": []}
    return None


def read_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def icon_data(path: str) -> str:
    """The icon at path as a data: URL. Steam's pages can't load file://
    images, so the panel gets the bytes; only the engine's own icons."""
    icons = os.path.realpath(os.path.join(decky.DECKY_USER_HOME, ".local/share/icons/hicolor"))
    real = os.path.realpath(path or "")
    if not real.startswith(icons + os.sep) or not real.endswith(".png"):
        return ""
    try:
        with open(real, "rb") as fh:
            data = fh.read(512 * 1024)
    except OSError:
        return ""
    return "data:image/png;base64," + base64.b64encode(data).decode()


class Plugin:
    async def icon(self, path):
        return await asyncio.to_thread(icon_data, path)

    async def status(self):
        return await asyncio.to_thread(engine, "status")

    async def discover(self):
        return await asyncio.to_thread(engine, "discover", timeout=120)

    async def jobs(self):
        return await asyncio.to_thread(engine_if_needed, "jobs")

    async def install(self, app):
        return await asyncio.to_thread(engine, "install", app)

    async def update(self, app):
        return await asyncio.to_thread(engine, "update", app)

    async def remove(self, app, wipe=False):
        return await asyncio.to_thread(engine, "remove", app, *(["--wipe"] if wipe else []))

    async def cancel(self, job):
        return await asyncio.to_thread(engine, "cancel", job)

    async def starter(self):
        return await asyncio.to_thread(engine, "starter")

    async def bundle(self, bundle_id):
        return await asyncio.to_thread(engine, "bundle", bundle_id)

    async def bios(self, app):
        return await asyncio.to_thread(engine, "bios", app)

    async def check_updates(self):
        return await asyncio.to_thread(engine, "check-updates", timeout=180)

    async def update_all(self):
        return await asyncio.to_thread(engine, "update-all")

    async def library(self, where=None):
        return await asyncio.to_thread(engine, "library", *([where] if where else []), timeout=600)

    async def reset(self, app):
        return await asyncio.to_thread(engine, "reset", app)

    async def sizes(self):
        return await asyncio.to_thread(engine, "sizes", timeout=60)

    async def inspect(self, path):
        return await asyncio.to_thread(engine, "inspect", path)

    async def add_game(self, path, as_="", name="", app="", proton=""):
        args = ["add-game", path]
        for flag, value in (("--as", as_), ("--name", name), ("--app", app), ("--proton", proton)):
            if value:
                args += [flag, value]
        return await asyncio.to_thread(engine, *args, timeout=300)

    async def add_file(self, path):
        return await asyncio.to_thread(engine, "add-file", path)

    async def art(self, title):
        return await asyncio.to_thread(engine, "art", title, timeout=90)

    async def store_games(self):
        return await asyncio.to_thread(engine_if_needed, "store-games")

    async def add_store_game(self, store, gid, proton=""):
        return await asyncio.to_thread(engine, "add-store-game", store, gid,
                                       *(["--proton", proton] if proton else []))

    async def added(self):
        return await asyncio.to_thread(engine, "added")

    async def remove_added(self, key):
        return await asyncio.to_thread(engine, "remove-added", key)

    async def compat_done(self, key):
        return await asyncio.to_thread(engine, "compat-done", key)

    async def desktop(self):
        return await asyncio.to_thread(engine, "desktop")

    async def steam_pending(self):
        return await asyncio.to_thread(engine_if_needed, "steam-pending")

    async def steam_made(self, app, appid):
        return await asyncio.to_thread(engine, "steam-made", app, str(int(appid)))

    async def steam_gone(self, app):
        return await asyncio.to_thread(engine, "steam-gone", app)

    async def _main(self):
        # Icons for the store, fetched once in the background.
        await asyncio.to_thread(engine, "icons", timeout=300)

    async def _unload(self):
        pass
