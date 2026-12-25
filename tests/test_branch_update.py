"""Updates built from a branch: the right files, signed, and installable over an edited 1.5."""
import importlib.util
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("branch_update", ROOT / "scripts/build-branch-update.py")
B = importlib.util.module_from_spec(spec)
spec.loader.exec_module(B)
U = B.U

FAN = "sm8650-overlay/usr/lib/konkr/konkrd"
GONE = "steamos-overlay/usr/lib/old"
SAME = "steamos-overlay/etc/same.conf"
HELD = B.HELD[1]
NEW = next(p for p in B.ADDED if "wait-online" in p)


class BranchUpdate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.repo, self.device = self.temp / "repo", self.temp / "device"
        for who in ("official", "mine"):
            subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", self.temp / f"{who}.pem"], check=True, capture_output=True)
            subprocess.run(["openssl", "pkey", "-in", self.temp / f"{who}.pem", "-pubout", "-out", self.temp / f"{who}.pub"], check=True)
        self.repo.mkdir()
        self.git("init", "-q")
        files = {FAN: "hot", GONE: "x", SAME: "same", HELD: "120", B.PUBLIC_KEY: (self.temp / "official.pub").read_text()}
        for path, text in files.items():
            self.put(self.repo / path, text)
            self.put(self.device / path.split("-overlay/", 1)[1], text)
        self.put(self.device / "usr/bin/other", "not from the repository")
        (self.device / "opt").mkdir()
        self.base_commit = self.commit()
        self.base = self.official()
        self.put(self.repo / FAN, "cool")
        self.put(self.repo / HELD, "60")
        self.put(self.repo / NEW, "timeout")
        (self.repo / GONE).unlink()
        self.put(self.repo / "docs/x.md", "x")
        self.commit()

    def put(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "x")
        return self.git("rev-parse", "HEAD")

    def official(self, key="official.pem"):
        work = self.temp / "work"
        work.mkdir(exist_ok=True)
        inventory = U.walk_managed(lambda p: self.device / p.split("/", 1)[1] if p.startswith("root/") else None, skip_etc=True)
        (work / "manifest.json").write_text(json.dumps({"format": 2, "architecture": "aarch64", "version": "1.5",
                                                        "devices": ["AYN Thor"], "blobs": [], "inventory": inventory}))
        U.sign_manifest(work / "manifest.json", self.temp / key, work / "manifest.sig")
        with tarfile.open(self.temp / "base.sau", "w:gz") as tf:
            for name in ("manifest.json", "manifest.sig"):
                tf.add(work / name, name)
            big = self.temp / "big"
            big.write_bytes(os.urandom(300_000))
            tf.add(big, "blobs/big")
        return self.temp / "base.sau"

    def build(self):
        out = self.temp / "out.sau"
        changed, _ = B.build(self.repo, self.base, "1.5.1", self.temp / "mine.pem", out, base_commit=self.base_commit)
        return out, changed

    def test_installs_over_an_edited_release(self):
        self.base.write_bytes(self.base.read_bytes()[:200_000])     # the start is enough
        out, changed = self.build()
        self.assertEqual(changed, sorted(["root/" + FAN.split("/", 1)[1], "root/" + GONE.split("/", 1)[1], *B.ADDED[NEW]]))
        got = self.temp / "got"
        got.mkdir()
        U.extract_members(out, got, ("manifest.json", "manifest.sig"))
        U.verify_signature(got / "manifest.json", got / "manifest.sig", self.temp / "mine.pub")
        with self.assertRaises(ValueError):
            U.verify_signature(got / "manifest.json", got / "manifest.sig", self.temp / "official.pub")
        self.assertEqual(U.package_format(out), 2)
        manifest = json.loads((got / "manifest.json").read_text())
        for path in (FAN, SAME, HELD):                              # edited by hand on the device
            self.put(self.device / path.split("/", 1)[1], "edited")
        plan = U.make_plan(manifest["inventory"], self.device, self.temp / "home", self.temp / "boot")
        need = {manifest["inventory"][k]["f"][4] for k in plan["write"]}
        self.assertLessEqual(need, set(manifest["blobs"]))
        self.assertEqual(plan["delete"], ["root/usr/lib/old"])
        with tarfile.open(out) as tf:
            text = {k: tf.extractfile(f"blobs/{manifest['inventory'][k]['f'][4][:2]}/{manifest['inventory'][k]['f'][4]}").read().decode()
                    for k in plan["write"]}
        self.assertEqual(text["root/" + FAN.split("/", 1)[1]], "cool")
        self.assertEqual(text["root/" + HELD.split("/", 1)[1]], "120")
        self.assertEqual(text[B.ADDED[NEW][0]], "timeout")
        self.assertIn(str(Path(B.ADDED[NEW][0]).parent), plan["mkdir"])

    def test_a_file_without_a_place_stops_the_build(self):
        self.put(self.repo / "steamos-overlay/usr/lib/unknown", "?")
        self.commit()
        with self.assertRaises(SystemExit) as stop:
            self.build()
        self.assertIn("usr/lib/unknown", str(stop.exception))

    def test_a_base_with_another_signature_is_refused(self):
        self.base = self.official("mine.pem")
        with self.assertRaises(ValueError):
            self.build()

    def test_the_lists_name_real_files(self):
        for path in (*B.HELD, *B.ADDED, B.PUBLIC_KEY):
            self.assertTrue((ROOT / path).is_file(), path)

    def test_updates_come_from_this_repository(self):
        self.assertIn('REPO = "Slangnes/Zaviya"', (ROOT / "steamos-overlay/usr/lib/steamos-arm/update-agent").read_text())


if __name__ == "__main__":
    unittest.main()
