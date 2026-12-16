"""A07D offline integrity checks only."""
import hashlib
import stat
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch
from pathlib import Path

from tools.rc_inventory import inventory, verify


class InventoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "sbom.json"
        self.file.write_bytes(b"abc")
        self.rev = "a" * 40
        self.tree = "b" * 40
        self.repository = Path(__file__).resolve().parents[1]
        self.git_source, self.git_tree = subprocess.check_output(
            ["git", "show", "-s", "--format=%H %T", "HEAD"],
            cwd=self.repository,
            text=True,
        ).split()

    def test_empty_and_invalid_source(self):
        with self.assertRaises(ValueError):
            inventory(self.root, "main", self.tree)
        self.file.unlink()
        with self.assertRaises(ValueError):
            inventory(self.root, self.rev, self.tree)

    def test_integrity(self):
        manifest = inventory(self.root, self.rev, self.tree)
        digest = hashlib.sha256(manifest).hexdigest()
        self.assertIn(hashlib.sha256(b"abc").hexdigest().encode(), manifest)
        self.assertIn(b'"schema":"gpm.a07d.inventory.v1"', manifest)
        self.assertIn(b'"disposition":"INVENTORY_ONLY"', manifest)
        check = lambda: verify(self.root, self.rev, self.tree, manifest, digest)
        check()
        for args in [(self.tree, self.rev, manifest, digest),
                     (self.rev, self.tree, manifest, "0" * 64),
                     (self.rev, self.tree, manifest + b" ", digest)]:
            with self.assertRaises(ValueError):
                verify(self.root, *args)
        extra = self.root / "extra"
        extra.write_bytes(b"")
        with self.assertRaises(ValueError):
            check()
        extra.unlink()
        self.file.write_bytes(b"abd")
        with self.assertRaises(ValueError):
            check()
        self.file.unlink()
        with self.assertRaises(ValueError):
            check()

    def test_git_revision_is_bound_to_its_actual_tree(self):
        manifest = inventory(
            self.root, self.git_source, self.git_tree, self.repository
        )
        digest = hashlib.sha256(manifest).hexdigest()
        verify(
            self.root, self.git_source, self.git_tree, manifest, digest, self.repository
        )
        with self.assertRaisesRegex(ValueError, "do not match"):
            inventory(self.root, self.git_source, "0" * 40, self.repository)

    def test_inventory_works_without_windows_attribute_constants(self):
        portable_stat = types.SimpleNamespace(S_ISDIR=stat.S_ISDIR, S_ISREG=stat.S_ISREG)
        with patch("tools.rc_inventory.stat", portable_stat):
            result = inventory(self.root, self.git_source, self.git_tree, self.repository)
        self.assertIn(self.git_source.encode(), result)

    def test_inventory_rejects_reparse_points(self):
        reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        win_stat = types.SimpleNamespace(
            FILE_ATTRIBUTE_REPARSE_POINT=reparse_point,
            S_ISDIR=stat.S_ISDIR,
            S_ISREG=stat.S_ISREG,
        )
        metadata = types.SimpleNamespace(st_file_attributes=reparse_point, st_mode=stat.S_IFDIR)
        with patch("tools.rc_inventory.stat", win_stat), patch(
            "tools.rc_inventory.Path.lstat", return_value=metadata
        ), self.assertRaisesRegex(ValueError, "reparse point"):
            inventory(self.root, self.git_source, self.git_tree)

    def test_inventory_rejects_links_and_special_files(self):
        portable_stat = types.SimpleNamespace(S_ISDIR=stat.S_ISDIR, S_ISREG=stat.S_ISREG)
        metadata = types.SimpleNamespace(st_file_attributes=0, st_mode=stat.S_IFLNK)
        with patch("tools.rc_inventory.stat", portable_stat), patch(
            "tools.rc_inventory.Path.lstat", return_value=metadata
        ), self.assertRaisesRegex(ValueError, "link or special file"):
            inventory(self.root, self.git_source, self.git_tree)
