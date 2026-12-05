import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import FILES
from mld import patch, payload

RENDERER_FILES = {
    "index.html": FILES["dist/renderer/index.html"],
    "assets/default-space.js": FILES["dist/renderer/assets/default-space.js"],
    "assets/strategy.js": FILES["dist/renderer/assets/strategy.js"],
    "assets/presence.js": FILES["dist/renderer/assets/presence.js"],
}


def _manifest():
    return {"version": 1,
            "files": {rel: {"size": len(data),
                            "sha256": hashlib.sha256(data).hexdigest()}
                      for rel, data in RENDERER_FILES.items()}}


class PayloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "app"
        self.dir = self.root / "1.2.3"
        renderer = self.dir / "renderer"
        (renderer / "assets").mkdir(parents=True)
        for rel, data in RENDERER_FILES.items():
            (renderer / rel).write_bytes(data)
        (renderer / "integrity.json").write_text(
            json.dumps(_manifest(), indent=1) + "\n", encoding="utf-8")
        (self.dir / "payload.json").write_text(
            json.dumps({"version": "1.2.3", "renderer": "renderer/index.html"}),
            encoding="utf-8")
        (self.root / "state.json").write_text(
            json.dumps({"good": "1.2.3", "quarantined": []}), encoding="utf-8")
        self.cfg = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"MLD_CONFIG_DIR": self.cfg.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()
        self.cfg.cleanup()

    def target(self):
        return patch.Target("node", "http://10.0.0.9:4970", "tok", "key")

    def test_active_picks_good_payload(self):
        pl = payload.active(self.root)
        self.assertIsNotNone(pl)
        self.assertEqual(pl.version, "1.2.3")
        self.assertEqual(pl.renderer_dir, self.dir / "renderer")

    def test_newest_when_state_is_empty(self):
        (self.root / "state.json").write_text("{}", encoding="utf-8")
        self.assertEqual(payload.active(self.root).version, "1.2.3")

    def test_apply_patches_and_rehashes_manifest(self):
        pl = payload.active(self.root)
        changed = payload.apply(pl, [self.target()], validate=False)
        self.assertIn("/renderer/assets/default-space.js", changed)
        self.assertEqual(payload.read_marker(pl), patch.marker_for([self.target()]))
        checked, damaged = payload.verify_integrity(pl)
        self.assertGreater(checked, 0)
        self.assertEqual(damaged, [])
        data = (self.dir / "renderer/assets/default-space.js").read_bytes()
        self.assertIn(b"http://10.0.0.9:4970", data)

    def test_restore_puts_originals_back(self):
        pl = payload.active(self.root)
        original = (self.dir / "renderer/assets/default-space.js").read_bytes()
        payload.apply(pl, [self.target()], validate=False)
        self.assertTrue(payload.restore(pl))
        self.assertEqual((self.dir / "renderer/assets/default-space.js").read_bytes(), original)
        _, damaged = payload.verify_integrity(pl)
        self.assertEqual(damaged, [])


if __name__ == "__main__":
    unittest.main()
