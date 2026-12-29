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

"""Tests for the italy_yaml loader"""

import unittest
from datetime import datetime, timezone

from cms.db import Group
from cmscontrib.loaders.italy_yaml import YamlLoader
from cmstestsuite.unit_tests.filesystemmixin import FileSystemMixin


class TestAnalysisMode(FileSystemMixin, unittest.TestCase):

    def load_main_group(self, contest_yaml: str) -> Group:
        """Return the main group of the contest described by contest_yaml."""
        self.write_file("contest.yaml", contest_yaml.encode("utf-8"))
        contest, _, _ = YamlLoader(self.base_dir, None).get_contest()
        return contest.main_group

    def assert_analysis_mode(self, group: Group):
        self.assertTrue(group.analysis_enabled)
        self.assertEqual(group.analysis_start,
                         datetime(2027, 4, 24, 13, tzinfo=timezone.utc))
        self.assertEqual(group.analysis_stop,
                         datetime(2027, 4, 25, 13, tzinfo=timezone.utc))

    def test_without_groups(self):
        self.assert_analysis_mode(self.load_main_group("""
name: contest
description: Contest
token_mode: disabled
start: 2027-04-23T09:00:00Z
stop: 2027-04-23T13:00:00Z
analysis_enabled: true
analysis_start: 2027-04-24T13:00:00Z
analysis_stop: 2027-04-25T13:00:00Z
"""))

    def test_with_groups(self):
        self.assert_analysis_mode(self.load_main_group("""
name: contest
description: Contest
token_mode: disabled
groups:
  - name: main
    start: 2027-04-23T09:00:00Z
    stop: 2027-04-23T13:00:00Z
    analysis_enabled: true
    analysis_start: 2027-04-24T13:00:00Z
    analysis_stop: 2027-04-25T13:00:00Z
"""))


if __name__ == "__main__":
    unittest.main()
