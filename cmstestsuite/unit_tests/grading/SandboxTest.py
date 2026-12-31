#!/usr/bin/env python3

# Contest Management System - http://cms-dev.github.io/
# Copyright © 2014 Stefano Maggiolo <s.maggiolo@gmail.com>
# Copyright © 2014 Giovanni Mascellani <mascellani@poisson.phc.unipi.it>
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

"""Tests for general utility functions."""

import errno
import io
import os
import shutil
import stat
import tempfile
import unittest

from cms.grading.Sandbox import Sandbox, Truncator


class _NoIsolateSandbox(Sandbox):
    """Sandbox subclass using a real temp directory without calling isolate."""

    def initialize_isolate(self):
        pass

    def cleanup(self, delete=False):
        if delete and os.path.exists(self._outer_dir):
            shutil.rmtree(self._outer_dir)


class TestTruncator(unittest.TestCase):
    """Test the class Truncator."""
    def setUp(self):
        pass

    def tearDown(self):
        pass

    def perform_truncator_test(self, orig_len, trunc_len, read_chunk_size):
        back_file = io.BytesIO(b'a' * orig_len)
        truncator = Truncator(back_file, trunc_len)
        buf = truncator.read(read_chunk_size)
        read_len = 0
        while len(buf) > 0:
            read_len += len(buf)
            buf = truncator.read(read_chunk_size)
        self.assertEqual(read_len, min(trunc_len, orig_len))

    def test_long_file(self):
        """Read a file longer than requested truncation length.

        """
        self.perform_truncator_test(100, 40, 1000)

    def test_short_file(self):
        """Read a file shorter than requested truncation length.

        """
        self.perform_truncator_test(100, 400, 1000)

    def test_chunked_file(self):
        """Read a file in little chunks.

        """
        self.perform_truncator_test(100, 40, 7)


class TestSandboxSymlinkSafety(unittest.TestCase):
    """Test that Sandbox file operations do not follow symlinks or escape home."""

    def setUp(self):
        self.base_tmp = tempfile.mkdtemp(prefix="cms-sandbox-test-")
        self.sandbox = _NoIsolateSandbox(
            box_index=0, shard=None, name="symlink-test", temp_dir=self.base_tmp
        )
        self.secret_path = os.path.join(self.base_tmp, "host_secret.txt")
        with open(self.secret_path, "wb") as f:
            f.write(b"TOP_SECRET_HOST_CONTENT")
        os.chmod(self.secret_path, 0o600)

    def tearDown(self):
        self.sandbox.cleanup(delete=True)
        if os.path.exists(self.base_tmp):
            shutil.rmtree(self.base_tmp)

    def test_regular_file_operations_succeed(self):
        self.sandbox.create_file_from_string("normal.txt", b"hello world")
        self.assertTrue(self.sandbox.file_exists("normal.txt"))
        self.assertEqual(self.sandbox.get_file_to_string("normal.txt"), b"hello world")
        with self.sandbox.get_file_text("normal.txt") as f:
            self.assertEqual(f.read(), "hello world")
        self.assertTrue(stat.S_ISREG(self.sandbox.stat_file("normal.txt").st_mode))
        self.sandbox.remove_file("normal.txt")
        self.assertFalse(self.sandbox.file_exists("normal.txt"))

    def test_refuses_symlink_read_and_stat(self):
        link_path = os.path.join(self.sandbox._home, "compilation_stdout_0.txt")
        os.symlink(self.secret_path, link_path)

        self.assertFalse(self.sandbox.file_exists("compilation_stdout_0.txt"))
        with self.assertRaises(OSError) as ctx:
            self.sandbox.get_file("compilation_stdout_0.txt")
        self.assertEqual(ctx.exception.errno, errno.ELOOP)

        with self.assertRaises(OSError) as ctx:
            self.sandbox.get_file_text("compilation_stdout_0.txt")
        self.assertEqual(ctx.exception.errno, errno.ELOOP)

        with self.assertRaises(OSError) as ctx:
            self.sandbox.get_file_to_string("compilation_stdout_0.txt")
        self.assertEqual(ctx.exception.errno, errno.ELOOP)

        with self.assertRaises(OSError) as ctx:
            self.sandbox.stat_file("compilation_stdout_0.txt")
        self.assertEqual(ctx.exception.errno, errno.ELOOP)

    def test_refuses_intermediate_directory_symlink_and_traversal(self):
        dir_link = os.path.join(self.sandbox._home, "sub")
        os.symlink(self.base_tmp, dir_link)

        self.assertFalse(self.sandbox.file_exists("sub/host_secret.txt"))
        with self.assertRaises(OSError):
            self.sandbox.get_file("sub/host_secret.txt")

        with self.assertRaises(PermissionError):
            self.sandbox.get_file("../host_secret.txt")

        with self.assertRaises(PermissionError):
            self.sandbox.get_file(self.secret_path)

    def test_refuses_fifo_without_blocking(self):
        fifo_path = os.path.join(self.sandbox._home, "output_fifo")
        os.mkfifo(fifo_path)

        self.assertFalse(self.sandbox.file_exists("output_fifo"))
        with self.assertRaises(OSError):
            self.sandbox.get_file("output_fifo")

    def test_allow_writing_does_not_chmod_symlink_target(self):
        link_path = os.path.join(self.sandbox._home, "secret_link")
        os.symlink(self.secret_path, link_path)

        self.sandbox.allow_writing_all()
        self.assertEqual(stat.S_IMODE(os.stat(self.secret_path).st_mode), 0o600)

        self.sandbox.allow_writing_none()
        self.assertEqual(stat.S_IMODE(os.stat(self.secret_path).st_mode), 0o600)

        with self.assertRaises(OSError):
            self.sandbox.allow_writing_only(["secret_link"])
        self.assertEqual(stat.S_IMODE(os.stat(self.secret_path).st_mode), 0o600)

    def test_get_meta_reads_outer_dir_meta_file(self):
        self.sandbox.exec_num = 0
        meta_path = "%s.0" % self.sandbox.info_basename
        with open(meta_path, "wt", encoding="utf-8") as f:
            f.write("time:0.123\ntime-wall:0.456\ncg-mem:1024\n")
        self.sandbox.get_meta()
        self.assertAlmostEqual(self.sandbox.get_execution_time(), 0.123)
        self.assertEqual(self.sandbox.get_memory_used(), 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
