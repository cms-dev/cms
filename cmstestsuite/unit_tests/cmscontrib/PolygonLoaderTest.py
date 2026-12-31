#!/usr/bin/env python3

# Contest Management System - http://cms-dev.github.io/
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

"""Tests for the Polygon task loader."""

import hashlib
import os
import shutil
import tempfile
import unittest

from cmscontrib.loaders.polygon import PolygonTaskLoader


class _CaptureFileCacher:
    """Minimal FileCacher double that captures stored testcase bytes."""

    def __init__(self):
        self.files = {}

    def put_file_from_path(self, path, description):
        with open(path, "rb") as f:
            data = f.read()
        digest = hashlib.sha256(data).hexdigest()
        self.files[digest] = (path, description, data)
        return digest


def _write_problem_xml(package_root: str, testset_names: list[str]) -> None:
    testsets_xml = "\n".join(
        f"""    <testset name='{name}'>
      <time-limit>1000</time-limit>
      <memory-limit>268435456</memory-limit>
      <test-count>1</test-count>
    </testset>"""
        for name in testset_names
    )
    xml = f"""<?xml version='1.0' encoding='utf-8'?>
<problem>
  <names><name value='Polygon Loader Test'/></names>
  <judging input-file='' output-file=''>
{testsets_xml}
  </judging>
</problem>
"""
    with open(os.path.join(package_root, "problem.xml"), "wt", encoding="utf-8") as f:
        f.write(xml)


class TestPolygonTaskLoader(unittest.TestCase):
    """Test PolygonTaskLoader command-injection and path-traversal safety."""

    def setUp(self):
        self.base_tmp = tempfile.mkdtemp(prefix="cms-polygon-test-")
        self.pkg_dir = os.path.join(self.base_tmp, "sample_task")
        os.mkdir(self.pkg_dir)

    def tearDown(self):
        if os.path.exists(self.base_tmp):
            shutil.rmtree(self.base_tmp)

    def _create_testset_files(self, testset_name: str):
        ts_dir = os.path.join(self.pkg_dir, testset_name)
        os.makedirs(ts_dir, exist_ok=True)
        with open(os.path.join(ts_dir, "01"), "wb") as f:
            f.write(b"1 2\r\n")
        with open(os.path.join(ts_dir, "01.a"), "wb") as f:
            f.write(b"3\r\n")

    def test_shell_metacharacters_in_testset_name_do_not_execute_commands(self):
        marker_name = "polygon_cmd_inj_marker.out"
        marker_path = os.path.join(self.base_tmp, marker_name)
        payload = f"$(printf${{IFS}}PWNED>{marker_name})tests"

        self._create_testset_files(payload)
        self._create_testset_files("tests")
        _write_problem_xml(self.pkg_dir, [payload, "tests"])

        cacher = _CaptureFileCacher()
        prev_cwd = os.getcwd()
        os.chdir(self.base_tmp)
        try:
            loader = PolygonTaskLoader(self.pkg_dir, cacher)
            task = loader.get_task(get_statement=False)
        finally:
            os.chdir(prev_cwd)

        self.assertIsNotNone(task)
        self.assertIsNotNone(task.active_dataset)
        self.assertEqual(task.active_dataset.description, "tests")
        self.assertFalse(os.path.exists(marker_path))
        self.assertFalse(os.path.exists(os.path.join(self.pkg_dir, marker_name)))
        if loader.dos2unix_found:
            # Verify dos2unix actually converted CRLF -> LF on the literal file.
            with open(os.path.join(self.pkg_dir, payload, "01"), "rb") as f:
                self.assertEqual(f.read(), b"1 2\n")

    def test_rejects_path_traversal_and_invalid_testset_names(self):
        for bad_name in ("../outside", "a/b", "..", ".", "", "bad&#10;name"):
            _write_problem_xml(self.pkg_dir, [bad_name])
            cacher = _CaptureFileCacher()
            loader = PolygonTaskLoader(self.pkg_dir, cacher)
            with self.assertRaises(ValueError):
                loader.get_task(get_statement=False)

    def test_rejects_symlinked_testset_escaping_package(self):
        outside = os.path.join(self.base_tmp, "outside_dir")
        os.mkdir(outside)
        with open(os.path.join(outside, "01"), "wb") as f:
            f.write(b"in\n")
        with open(os.path.join(outside, "01.a"), "wb") as f:
            f.write(b"out\n")
        os.symlink(outside, os.path.join(self.pkg_dir, "tests"))
        _write_problem_xml(self.pkg_dir, ["tests"])

        cacher = _CaptureFileCacher()
        loader = PolygonTaskLoader(self.pkg_dir, cacher)
        with self.assertRaises(ValueError):
            loader.get_task(get_statement=False)


if __name__ == "__main__":
    unittest.main()
