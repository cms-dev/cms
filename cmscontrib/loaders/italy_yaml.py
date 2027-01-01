#!/usr/bin/env python3

# Contest Management System - http://cms-dev.github.io/
# Copyright © 2010-2014 Giovanni Mascellani <mascellani@poisson.phc.unipi.it>
# Copyright © 2010-2018 Stefano Maggiolo <s.maggiolo@gmail.com>
# Copyright © 2010-2012 Matteo Boscariol <boscarim@hotmail.com>
# Copyright © 2013-2018 Luca Wehrstedt <luca.wehrstedt@gmail.com>
# Copyright © 2014-2018 William Di Luigi <williamdiluigi@gmail.com>
# Copyright © 2015-2019 Luca Chiodini <luca@chiodini.org>
# Copyright © 2016 Andrea Cracco <guilucand@gmail.com>
# Copyright © 2018 Edoardo Morassutto <edoardo.morassutto@gmail.com>
# Copyright © 2026 Tobias Lenz <t_lenz94@web.de>
# Copyright © 2026 Jonathan Baumann <jonathan.baumann@edu.ruhr-uni-bochum.de>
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

import logging
import os
import os.path
import sys
from datetime import datetime, timedelta, timezone
from copy import deepcopy

import yaml

from cms import TOKEN_MODE_DISABLED, TOKEN_MODE_FINITE, TOKEN_MODE_INFINITE, \
    FEEDBACK_LEVEL_FULL, FEEDBACK_LEVEL_RESTRICTED, FEEDBACK_LEVEL_OI_RESTRICTED
from cms.db import Contest, User, Task, Statement, Attachment, Team, Dataset, \
    Manager, Testcase, Group
from cms.grading.languagemanager import LANGUAGES, HEADER_EXTS
from cmscommon.constants import \
    SCORE_MODE_MAX, SCORE_MODE_MAX_SUBTASK, SCORE_MODE_MAX_TOKENED_LAST
from cmscommon.crypto import build_password
from cmscontrib import touch
from .base_loader import ContestLoader, TaskLoader, UserLoader, TeamLoader, LANGUAGE_MAP


logger = logging.getLogger(__name__)


def getmtime(fname):
    return os.stat(fname).st_mtime


yaml_cache = {}

def load_yaml_from_path(path):
    if path in yaml_cache:
        return yaml_cache[path]
    with open(path, "rt", encoding="utf-8") as f:
        value = yaml.safe_load(f)
    yaml_cache[path] = value
    return deepcopy(value)


def load(src, dst, src_name, dst_name=None, conv=lambda i: i):
    """Execute:
      dst[dst_name] = conv(src[src_name])
    with the following features:

      * If src_name is a list, it tries each of its element as
        src_name, stopping when the first one succedes.

      * If dst_name is None, it is set to src_name; if src_name is a
        list, dst_name is set to src_name[0] (_not_ the one that
        succedes).

      * By default conv is the identity function.

      * If dst is None, instead of assigning the result to
        dst[dst_name] (which would cast an exception) it just returns
        it.

      * If src[src_name] doesn't exist, the behavior is different
        depending on whether dst is None or not: if dst is None,
        conv(None) is returned; if dst is not None, nothing is done
        (in particular, dst[dst_name] is _not_ assigned to conv(None);
        it is not assigned to anything!).

    """
    if dst is not None and dst_name is None:
        if isinstance(src_name, list):
            dst_name = src_name[0]
        else:
            dst_name = src_name
    res = None
    found = False
    if isinstance(src_name, list):
        for this_src_name in src_name:
            try:
                res = src[this_src_name]
            except KeyError:
                pass
            else:
                found = True
                break
    else:
        if src_name in src:
            found = True
            res = src[src_name]
    if dst is not None:
        if found:
            dst[dst_name] = conv(res)
    else:
        return conv(res)


def load_participations(conf: dict) -> list[dict]:
    """Read the participation list using either YAML spelling."""
    participations = load(conf, None, ["users", "utenti"])
    return [] if participations is None else participations


def parse_datetime(val):
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc)
    if isinstance(val, (int, float)):
        return datetime.fromtimestamp(val, timezone.utc)
    raise ValueError("Invalid datetime format.")


def make_timedelta(t):
    return timedelta(seconds=t)


class YamlLoader(ContestLoader, TaskLoader, UserLoader, TeamLoader):
    """Load a contest, task, user or team stored using the Italian IOI format.

    Given the filesystem location of a contest, task, user or team, stored
    using the Italian IOI format, parse those files and directories to produce
    data that can be consumed by CMS, i.e. the corresponding instances of the
    DB classes.

    """

    short_name = 'italy_yaml'
    description = 'Italian YAML-based format'

    @staticmethod
    def detect(path):
        """See docstring in class Loader."""
        # TODO - Not really refined...
        return os.path.exists(os.path.join(path, "contest.yaml")) or \
            os.path.exists(os.path.join(path, "task.yaml")) or \
            os.path.exists(os.path.join(os.path.dirname(path), "contest.yaml"))

    def get_task_loader(self, taskname):
        return YamlLoader(os.path.join(self.path, taskname), self.file_cacher)

    def get_participations(self) -> list[dict]:
        """List participants without updating the contest import markers."""
        conf = load_yaml_from_path(os.path.join(self.path, "contest.yaml"))
        return load_participations(conf)

    def get_contest(self):
        """See docstring in class ContestLoader."""
        if not os.path.exists(os.path.join(self.path, "contest.yaml")):
            logger.critical("File missing: \"contest.yaml\"")
            return None

        conf = load_yaml_from_path(os.path.join(self.path, "contest.yaml"))

        # Here we update the time of the last import
        touch(os.path.join(self.path, ".itime_contest"))
        # If this file is not deleted, then the import failed
        touch(os.path.join(self.path, ".import_error_contest"))

        args = {}

        # Contest information
        load(conf, args, ["name", "nome_breve"])
        load(conf, args, ["description", "nome"])
        load(conf, args, "allowed_localizations")
        load(conf, args, "languages")
        load(conf, args, "submissions_download_allowed")
        load(conf, args, "allow_questions")
        load(conf, args, "allow_user_tests")
        load(conf, args, "score_precision")

        logger.info("Loading parameters for contest %s.", args["name"])

        # Logging in
        load(conf, args, "block_hidden_participations")
        load(conf, args, "allow_password_authentication")
        load(conf, args, "allow_registration")
        load(conf, args, "ip_restriction")
        load(conf, args, "ip_autologin")

        # Token parameters
        # Use the new token settings format if detected.
        if "token_mode" in conf:
            load(conf, args, "token_mode")
            load(conf, args, "token_max_number")
            load(conf, args, "token_min_interval", conv=make_timedelta)
            load(conf, args, "token_gen_initial")
            load(conf, args, "token_gen_number")
            load(conf, args, "token_gen_interval", conv=make_timedelta)
            load(conf, args, "token_gen_max")
        # Otherwise fall back on the old one.
        else:
            logger.warning(
                "contest.yaml uses a deprecated format for token settings "
                "which will soon stop being supported, you're advised to "
                "update it.")
            # Determine the mode.
            if conf.get("token_initial", None) is None:
                args["token_mode"] = TOKEN_MODE_DISABLED
            elif conf.get("token_gen_number", 0) > 0 and \
                    conf.get("token_gen_time", 0) == 0:
                args["token_mode"] = TOKEN_MODE_INFINITE
            else:
                args["token_mode"] = TOKEN_MODE_FINITE
            # Set the old default values.
            args["token_gen_initial"] = 0
            args["token_gen_number"] = 0
            args["token_gen_interval"] = timedelta()
            # Copy the parameters to their new names.
            load(conf, args, "token_total", "token_max_number")
            load(conf, args, "token_min_interval", conv=make_timedelta)
            load(conf, args, "token_initial", "token_gen_initial")
            load(conf, args, "token_gen_number")
            load(conf, args, "token_gen_time", "token_gen_interval",
                 conv=make_timedelta)
            load(conf, args, "token_max", "token_gen_max")
            # Remove some corner cases.
            if args["token_gen_initial"] is None:
                args["token_gen_initial"] = 0
            if args["token_gen_interval"].total_seconds() == 0:
                args["token_gen_interval"] = timedelta(minutes=1)

        # Times
        main_group = {}
        load(conf, main_group, ["start", "inizio"])
        load(conf, main_group, ["stop", "fine"])
        load(conf, args, ["timezone"])
        load(conf, main_group, ["per_user_time"])

        # Limits
        load(conf, args, "max_submission_number")
        load(conf, args, "max_user_test_number")
        load(conf, args, "min_submission_interval", conv=make_timedelta)
        load(conf, args, "min_user_test_interval", conv=make_timedelta)

        # Analysis mode
        load(conf, main_group, "analysis_enabled")
        load(conf, main_group, "analysis_start")
        load(conf, main_group, "analysis_stop")

        # Groups
        main_group_name: str | None = load(conf, None, "main_group")
        groups: list[dict] | None = load(conf, None, "groups")

        if groups is None:
            main_group["name"] = "default"
            args["groups"] = [self.make_group(main_group)]
            args["main_group"] = args["groups"][0]
        else:
            if main_group:
                logger.critical("You should not specify `start', `stop', "
                               "`analysis_start', `analysis_end', or "
                               "`analysis_enabled' when using groups")
                sys.exit(1)

            if main_group_name is None:
                if len(groups) == 1:
                    main_group_name = groups[0]["name"]
                else:
                    main_group_name = "main"

            args["groups"] = [self.make_group(g) for g in groups]
            args["main_group"] = [g for g in args["groups"]
                                    if g.name == main_group_name][0]

        tasks: list[str] | None = load(conf, None, ["tasks", "problemi"])
        participations = load_participations(conf)
        for p in participations:
            p["password"] = build_password(p["password"])

        # Import was successful
        os.remove(os.path.join(self.path, ".import_error_contest"))

        logger.info("Contest parameters loaded.")

        return Contest(**args), tasks, participations

    @staticmethod
    def make_group(g_dict: dict) -> Group | None:
        """Build a Group object from a dict"""
        args = {}
        for key in ["start", "stop", "analysis_stop", "analysis_end"]:
            if key in g_dict:
                args[key] = parse_datetime(g_dict[key])
        for key in ["name", "analysis_enabled"]:
            if key in g_dict:
                args[key] = g_dict[key]
        if "per_user_time" in g_dict:
            args["per_user_time"] = make_timedelta(g_dict["per_user_time"])
        return Group(**args)

    def get_user(self):
        """See docstring in class UserLoader."""

        if not os.path.exists(os.path.join(os.path.dirname(self.path),
                                           "contest.yaml")):
            logger.critical("File missing: \"contest.yaml\"")
            return None

        username = os.path.basename(self.path)
        logger.info("Loading parameters for user %s.", username)

        conf = load_yaml_from_path(
            os.path.join(os.path.dirname(self.path), "contest.yaml"))

        args = {}

        conf = load(conf, None, ["users", "utenti"])

        for user in conf:
            if user["username"] == username:
                conf = user
                break
        else:
            logger.critical("The specified user cannot be found.")
            return None

        load(conf, args, "username")
        load(conf, args, "password", conv=build_password)

        load(conf, args, ["first_name", "nome"])
        load(conf, args, ["last_name", "cognome"])

        if "first_name" not in args:
            args["first_name"] = ""
        if "last_name" not in args:
            args["last_name"] = args["username"]

        logger.info("User parameters loaded.")

        return User(**args)

    def get_team(self):
        """See docstring in class TeamLoader."""

        if not os.path.exists(os.path.join(os.path.dirname(self.path),
                                           "contest.yaml")):
            logger.critical("File missing: \"contest.yaml\"")
            return None

        team_code = os.path.basename(self.path)
        logger.info("Loading parameters for team %s.", team_code)

        conf = load_yaml_from_path(
            os.path.join(os.path.dirname(self.path), "contest.yaml"))

        args = {}

        conf = load(conf, None, "teams")

        for team in conf:
            if team["code"] == team_code:
                conf = team
                break
        else:
            logger.critical("The specified team cannot be found.")
            return None

        load(conf, args, "code")
        load(conf, args, "name")

        logger.info("Team parameters loaded.")

        return Team(**args)

    def get_task(self, get_statement=True) -> Task | None:
        """See docstring in class TaskLoader."""
        name = os.path.split(self.path)[1]

        if (not os.path.exists(os.path.join(self.path, "task.yaml"))) and \
           (not os.path.exists(os.path.join(self.path, "..", name + ".yaml"))):
            logger.critical("File missing: \"task.yaml\"")
            return None

        # We first look for the yaml file inside the task folder,
        # and eventually fallback to a yaml file in its parent folder.
        try:
            conf = load_yaml_from_path(os.path.join(self.path, "task.yaml"))
        except OSError as err:
            try:
                deprecated_path = os.path.join(self.path, "..", name + ".yaml")
                conf = load_yaml_from_path(deprecated_path)

                logger.warning("You're using a deprecated location for the "
                               "task.yaml file. You're advised to move %s to "
                               "%s.", deprecated_path,
                               os.path.join(self.path, "task.yaml"))
            except OSError:
                # Since both task.yaml and the (deprecated) "../taskname.yaml"
                # are missing, we will only warn the user that task.yaml is
                # missing (to avoid encouraging the use of the deprecated one)
                raise err

        # Here we update the time of the last import
        touch(os.path.join(self.path, ".itime"))
        # If this file is not deleted, then the import failed
        touch(os.path.join(self.path, ".import_error"))

        args = {}

        load(conf, args, ["name", "nome_breve"])
        load(conf, args, ["title", "nome"])

        if name != args["name"]:
            logger.info("The task name (%s) and the directory name (%s) are "
                        "different. The former will be used.", args["name"],
                        name)

        if args["name"] == args["title"]:
            logger.warning("Short name equals long name (title). "
                           "Please check.")

        name = args["name"]

        logger.info("Loading parameters for task %s.", name)

        if get_statement:
            # The language of testo.pdf / statement.pdf, defaulting to 'it'
            primary_language = load(conf, None, "primary_language")
            if primary_language is None:
                primary_language = "it"

            statement = None
            for localized_statement in ["statement", "testo"]:
                if os.path.exists(os.path.join(self.path, localized_statement)):
                    # Ensure that only one folder exists: either testo/ or statement/
                    if statement is not None:
                        logger.critical(
                            "Both testo/ and statement/ are present. This is likely an error."
                        )
                        sys.exit(1)
                    statement = localized_statement

            if statement is None:
                logger.critical("Statement folder not found.")
                sys.exit(1)

            single_statement_path = os.path.join(
                self.path, statement, "%s.pdf" % statement)
            if not os.path.exists(single_statement_path):
                single_statement_path = None

            multi_statement_paths = {}
            for lang, lang_code in LANGUAGE_MAP.items():
                path = os.path.join(self.path, statement, "%s.pdf" % lang)
                if os.path.exists(path):
                    multi_statement_paths[lang_code] = path

            if len(multi_statement_paths) > 0:
                # Ensure that either a statement.pdf or testo.pdf is specified,
                # or a list of <lang>.pdf files are specified, but not both,
                # unless statement.pdf or testo.pdf is a symlink, in which case
                # we let it slide.
                if single_statement_path is not None and not os.path.islink(
                    single_statement_path
                ):
                    logger.warning(
                        f"A statement (not a symlink!) is present at {single_statement_path} "
                        f"but {len(multi_statement_paths)} more multi-language statements "
                        "were found. This is likely an error. Proceeding with "
                        "importing the multi-language files only."
                    )
                statements_to_import = multi_statement_paths
            else:
                statements_to_import = {
                    primary_language: single_statement_path}

            if primary_language not in statements_to_import.keys():
                logger.critical(
                    "Couldn't find statement for primary language %s, aborting." % primary_language)
                sys.exit(1)

            args["statements"] = dict()
            for lang_code, statement_path in statements_to_import.items():
                digest = self.file_cacher.put_file_from_path(
                    statement_path,
                    "Statement for task %s (lang: %s)" % (name, lang_code),
                )
                args["statements"][lang_code] = Statement(lang_code, digest)

            args["primary_statements"] = [primary_language]

        args["submission_format"] = ["%s.%%l" % name]

        # Import the feedback level when explicitly set
        # (default behaviour is restricted)
        if conf.get("feedback_level", None) == FEEDBACK_LEVEL_FULL:
            args["feedback_level"] = FEEDBACK_LEVEL_FULL
        elif conf.get("feedback_level", None) == FEEDBACK_LEVEL_RESTRICTED:
            args["feedback_level"] = FEEDBACK_LEVEL_RESTRICTED
        elif conf.get("feedback_level", None) == FEEDBACK_LEVEL_OI_RESTRICTED:
            args["feedback_level"] = FEEDBACK_LEVEL_OI_RESTRICTED

        if conf.get("score_mode", None) == SCORE_MODE_MAX:
            args["score_mode"] = SCORE_MODE_MAX
        elif conf.get("score_mode", None) == SCORE_MODE_MAX_SUBTASK:
            args["score_mode"] = SCORE_MODE_MAX_SUBTASK
        elif conf.get("score_mode", None) == SCORE_MODE_MAX_TOKENED_LAST:
            args["score_mode"] = SCORE_MODE_MAX_TOKENED_LAST

        # Use the new token settings format if detected.
        if "token_mode" in conf:
            load(conf, args, "token_mode")
            load(conf, args, "token_max_number")
            load(conf, args, "token_min_interval", conv=make_timedelta)
            load(conf, args, "token_gen_initial")
            load(conf, args, "token_gen_number")
            load(conf, args, "token_gen_interval", conv=make_timedelta)
            load(conf, args, "token_gen_max")
        # Otherwise fall back on the old one.
        else:
            logger.warning(
                "task.yaml uses a deprecated format for token settings which "
                "will soon stop being supported, you're advised to update it.")
            # Determine the mode.
            if conf.get("token_initial", None) is None:
                args["token_mode"] = TOKEN_MODE_DISABLED
            elif conf.get("token_gen_number", 0) > 0 and \
                    conf.get("token_gen_time", 0) == 0:
                args["token_mode"] = TOKEN_MODE_INFINITE
            else:
                args["token_mode"] = TOKEN_MODE_FINITE
            # Set the old default values.
            args["token_gen_initial"] = 0
            args["token_gen_number"] = 0
            args["token_gen_interval"] = timedelta()
            # Copy the parameters to their new names.
            load(conf, args, "token_total", "token_max_number")
            load(conf, args, "token_min_interval", conv=make_timedelta)
            load(conf, args, "token_initial", "token_gen_initial")
            load(conf, args, "token_gen_number")
            load(conf, args, "token_gen_time", "token_gen_interval",
                 conv=make_timedelta)
            load(conf, args, "token_max", "token_gen_max")
            # Remove some corner cases.
            if args["token_gen_initial"] is None:
                args["token_gen_initial"] = 0
            if args["token_gen_interval"].total_seconds() == 0:
                args["token_gen_interval"] = timedelta(minutes=1)

        load(conf, args, "max_submission_number")
        load(conf, args, "max_user_test_number")
        load(conf, args, "min_submission_interval", conv=make_timedelta)
        load(conf, args, "min_user_test_interval", conv=make_timedelta)

        # Attachments
        args["attachments"] = dict()
        if os.path.exists(os.path.join(self.path, "att")):
            for filename in os.listdir(os.path.join(self.path, "att")):
                digest = self.file_cacher.put_file_from_path(
                    os.path.join(self.path, "att", filename),
                    "Attachment %s for task %s" % (filename, name))
                args["attachments"][filename] = Attachment(filename, digest)

        # Score precision.
        load(conf, args, "score_precision")

        task = Task(**args)

        args = {}
        args["task"] = task
        args["description"] = conf.get("version", "Default")
        args["autojudge"] = False

        load(conf, args, ["time_limit", "timeout"], conv=float)
        # The Italian YAML format specifies memory limits in MiB.
        load(conf, args, ["memory_limit", "memlimit"],
             conv=lambda mb: mb * 1024 * 1024)

        # Builds the parameters that depend on the task type
        args["managers"] = []
        infile_param = conf.get("infile", "input.txt")
        outfile_param = conf.get("outfile", "output.txt")

        # If there is sol/grader.%l for some language %l, then,
        # presuming that the task type is Batch, we retrieve graders
        # in the form sol/grader.%l
        graders = False
        stubs = False
        for lang in LANGUAGES:
            if os.path.exists(os.path.join(
                    self.path, "sol", "grader%s" % lang.source_extension)):
                graders = True
            if os.path.exists(os.path.join(
                    self.path, "sol", "stub%s" % lang.source_extension)):
                stubs = True

        if graders and stubs:
            logger.critical("Task contains both sol/grader and sol/stub")
            return None
        elif graders:
            # Read grader for each language
            for lang in LANGUAGES:
                extension = lang.source_extension
                grader_filename = os.path.join(
                    self.path, "sol", "grader%s" % extension)
                if os.path.exists(grader_filename):
                    digest = self.file_cacher.put_file_from_path(
                        grader_filename,
                        "Grader for task %s and language %s" %
                        (task.name, lang))
                    args["managers"] += [
                        Manager("grader%s" % extension, digest)]
                else:
                    logger.warning("Grader for language %s not found ", lang)
            compilation_param = "grader"
        elif stubs:
            # Read stub for each language, storing as grader
            for lang in LANGUAGES:
                extension = lang.source_extension
                stub_filename = os.path.join(
                    self.path, "sol", "stub%s" % extension)
                if os.path.exists(stub_filename):
                    logger.info(
                        "Found legacy stub for language %s, importing as grader%s",
                        lang, extension)
                    digest = self.file_cacher.put_file_from_path(
                        stub_filename,
                        "Grader for task %s and language %s" %
                        (task.name, lang))
                    args["managers"] += [
                        Manager("grader%s" % extension, digest)]
                else:
                    logger.warning("Stub for language %s not found ", lang)
            compilation_param = "grader"
        if graders or stubs:
            # Read managers with other known file extensions
            for other_filename in os.listdir(os.path.join(self.path, "sol")):
                if any(other_filename.endswith(header)
                       for header in HEADER_EXTS):
                    digest = self.file_cacher.put_file_from_path(
                        os.path.join(self.path, "sol", other_filename),
                        "Manager %s for task %s" % (other_filename, task.name))
                    args["managers"] += [
                        Manager(other_filename, digest)]
        else:
            compilation_param = "alone"

        # If there is check/checker (or equivalent), then, presuming
        # that the task type is Batch or OutputOnly, we retrieve the
        # comparator
        paths = [os.path.join(self.path, "check", "checker"),
                 os.path.join(self.path, "cor", "correttore")]
        for path in paths:
            if os.path.exists(path):
                digest = self.file_cacher.put_file_from_path(
                    path,
                    "Manager for task %s" % task.name)
                args["managers"] += [
                    Manager("checker", digest)]
                evaluation_param = "comparator"
                break
        else:
            evaluation_param = "diff"

        # Override score_type if explicitly specified
        if "score_type" in conf and "score_type_parameters" in conf and "n_input" in conf:
            logger.info("Overriding 'score_type' and 'score_type_parameters' "
                        "as per task.yaml")
            n_input = conf["n_input"]
            load(conf, args, "score_type")
            load(conf, args, "score_type_parameters")
        else:
            if "score_type" in conf or "score_type_parameters" in conf:
                logger.warning("To override score type data, task.yaml must "
                               "specify all 'score_type', "
                               "'score_type_parameters' and "
                               "'n_input'.")

            # Detect subtasks by checking GEN
            gen_filename = os.path.join(self.path, 'gen', 'GEN')
            try:
                with open(gen_filename, "rt", encoding="utf-8") as gen_file:
                    subtasks = []
                    testcases = 0
                    points = None
                    for line in gen_file:
                        line = line.strip()
                        splitted = line.split('#', 1)

                        if len(splitted) == 1:
                            # This line represents a testcase, otherwise
                            # it's just a blank
                            if splitted[0] != '':
                                testcases += 1

                        else:
                            testcase, comment = splitted
                            testcase = testcase.strip()
                            comment = comment.strip()
                            testcase_detected = len(testcase) > 0
                            copy_testcase_detected = comment.startswith("COPY:")
                            subtask_detected = comment.startswith('ST:')

                            flags = [testcase_detected,
                                    copy_testcase_detected,
                                    subtask_detected]
                            if len([x for x in flags if x]) > 1:
                                raise Exception("No testcase and command in"
                                                " the same line allowed")

                            # This line represents a testcase and contains a
                            # comment, but the comment doesn't start a new
                            # subtask
                            if testcase_detected or copy_testcase_detected:
                                testcases += 1

                            # This line starts a new subtask
                            if subtask_detected:
                                # Close the previous subtask
                                if points is None:
                                    assert testcases == 0
                                else:
                                    subtasks.append([points, testcases])
                                # Open the new one
                                testcases = 0
                                points = int(comment[3:].strip())

                    # Close last subtask (if no subtasks were defined, just
                    # fallback to Sum)
                    if points is None:
                        args["score_type"] = "Sum"
                        total_value = float(conf.get("total_value", 100.0))
                        input_value = 0.0
                        n_input = testcases
                        if n_input != 0:
                            input_value = total_value / n_input
                        args["score_type_parameters"] = input_value
                    else:
                        subtasks.append([points, testcases])
                        assert 100 == sum([int(st[0]) for st in subtasks])
                        n_input = sum([int(st[1]) for st in subtasks])
                        args["score_type"] = "GroupMin"
                        args["score_type_parameters"] = subtasks

                    if "n_input" in conf:
                        assert int(conf['n_input']) == n_input

            # If gen/GEN doesn't exist, just fallback to Sum
            except OSError:
                args["score_type"] = "Sum"
                total_value = float(conf.get("total_value", 100.0))
                input_value = 0.0
                n_input = int(conf['n_input'])
                if n_input != 0:
                    input_value = total_value / n_input
                args["score_type_parameters"] = input_value

        # If output_only is set, then the task type is OutputOnly
        output_only = bool(conf.get('output_only', False))

        # If there is check/controller (or equivalent), then the task
        # type is Interactive
        controller_path = None
        for path in (os.path.join(self.path, "check", "controller"),
                     os.path.join(self.path, "cor", "controller")):
            if os.path.exists(path):
                controller_path = path
                break

        # If there is check/manager (or equivalent), then the task
        # type is Communication
        manager_path = None
        for path in (os.path.join(self.path, "check", "manager"),
                     os.path.join(self.path, "cor", "manager")):
            if os.path.exists(path):
                manager_path = path
                break

        if sum((controller_path is not None, manager_path is not None, output_only)) > 1:
            logger.critical("Can have at most one of manager, controller, and output_only")
            sys.exit(1)

        if controller_path is not None:
            args["task_type"] = "Interactive"
            logger.info("Task type Interactive")

            process_limit = conf.get("controller_process_limit", 200)
            concurrent = conf.get("interactive_concurrent", True)
            controller_memory_limit_mb = conf.get("controller_memory_limit", None)
            controller_time_limit = conf.get("controller_time_limit", None)
            controller_wall_limit = conf.get("controller_wall_time_limit", None)

            if controller_memory_limit_mb is None or controller_wall_limit is None:
                logger.critical("Interactive tasks require controller_memory_limit "
                                "and controller_wall_time_limit")
                sys.exit(1)

            # Solutions get a wall limit of 2*time_limit+1, but must finish
            # 1s before the controller's wall limit.
            time_limit = args.get("time_limit")
            if time_limit is not None and controller_wall_limit <= 2 * time_limit + 2:
                logger.warning("controller_wall_time_limit (%s) is not larger than "
                               "2*time_limit+2 (%s): solutions' wall time limit "
                               "will be reduced", controller_wall_limit,
                               2 * time_limit + 2)

            args["task_type_parameters"] = \
                [process_limit, compilation_param, concurrent,
                 controller_memory_limit_mb, controller_time_limit, controller_wall_limit]
            digest = self.file_cacher.put_file_from_path(
                controller_path,
                "Controller for task %s" % task.name)
            args["managers"] += [Manager("controller", digest)]

        elif manager_path is not None:
            num_processes = load(conf, None, "num_processes")
            if num_processes is None:
                num_processes = 1
            io_type = load(conf, None, "user_io")
            if io_type is not None:
                if io_type not in ["std_io", "fifo_io"]:
                    logger.warning("user_io incorrect. Valid options "
                                   "are 'std_io' and 'fifo_io'. "
                                   "Ignored.")
                    io_type = None
            logger.info("Task type Communication")
            args["task_type"] = "Communication"
            args["task_type_parameters"] = \
                [num_processes, compilation_param,
                 io_type or ("fifo_io" if compilation_param == "grader" else "std_io")]
            digest = self.file_cacher.put_file_from_path(
                manager_path,
                "Manager for task %s" % task.name)
            args["managers"] += [Manager("manager", digest)]

        elif output_only:
            args["task_type"] = "OutputOnly"
            args["time_limit"] = None
            args["memory_limit"] = None
            args["task_type_parameters"] = [evaluation_param]
            task.submission_format = ["output_%03d.txt" % i for i in range(n_input)]

        else:
            # Otherwise, the task type is Batch or BatchAndOutput
            args["task_type"] = "Batch"
            args["task_type_parameters"] = [
                compilation_param,
                [infile_param, outfile_param],
                evaluation_param,
            ]

            output_only_testcases = load(conf, None, "output_only_testcases",
                                         conv=lambda x: "" if x is None else x)
            output_optional_testcases = load(conf, None, "output_optional_testcases",
                                         conv=lambda x: "" if x is None else x)
            if len(output_only_testcases) > 0 or len(output_optional_testcases) > 0:
                args["task_type"] = "BatchAndOutput"
                output_only_codenames = set()
                if len(output_only_testcases) > 0:
                    output_only_codenames = \
                        {"%03d" % int(x.strip()) for x in output_only_testcases.split(',')}
                    args["task_type_parameters"].append(','.join(output_only_codenames))
                else:
                    args["task_type_parameters"].append("")
                output_codenames = set()
                if len(output_optional_testcases) > 0:
                    output_codenames = \
                        {"%03d" % int(x.strip()) for x in output_optional_testcases.split(',')}
                output_codenames.update(output_only_codenames)
                task.submission_format.extend(["output_%s.txt" % s for s in sorted(output_codenames)])

        args["testcases"] = []
        for i in range(n_input):
            input_digest = self.file_cacher.put_file_from_path(
                os.path.join(self.path, "input", "input%d.txt" % i),
                "Input %d for task %s" % (i, task.name))
            output_digest = self.file_cacher.put_file_from_path(
                os.path.join(self.path, "output", "output%d.txt" % i),
                "Output %d for task %s" % (i, task.name))
            test_codename = "%03d" % i
            args["testcases"] += [
                Testcase(test_codename, False, input_digest, output_digest)]
            add_attachment = False
            if args["task_type"] == "OutputOnly":
                task.attachments.set(
                    Attachment("input_%s.txt" % test_codename, input_digest))
            elif args["task_type"] == "BatchAndOutput":
                if output_codenames is not None and test_codename in output_codenames:
                    task.attachments.set(
                        Attachment("input_%s.txt" % test_codename, input_digest))

        public_testcases = load(conf, None, ["public_testcases", "risultati"],
                                conv=lambda x: "" if x is None else x)
        if public_testcases == "all":
            for t in args["testcases"]:
                t.public = True
        elif len(public_testcases) > 0:
            for x in public_testcases.split(","):
                args["testcases"][int(x.strip())].public = True
        args["testcases"] = dict((tc.codename, tc) for tc in args["testcases"])
        args["managers"] = dict((mg.filename, mg) for mg in args["managers"])

        dataset = Dataset(**args)
        task.active_dataset = dataset

        # Import was successful
        os.remove(os.path.join(self.path, ".import_error"))

        logger.info("Task parameters loaded.")

        return task

    def contest_has_changed(self):
        """See docstring in class ContestLoader."""
        name = os.path.split(self.path)[1]
        contest_yaml = os.path.join(self.path, "contest.yaml")

        if not os.path.exists(contest_yaml):
            logger.critical("File missing: \"contest.yaml\"")
            sys.exit(1)

        # If there is no .itime file, we assume that the contest has changed
        if not os.path.exists(os.path.join(self.path, ".itime_contest")):
            return True

        itime = getmtime(os.path.join(self.path, ".itime_contest"))

        # Check if contest.yaml has changed
        if getmtime(contest_yaml) > itime:
            return True

        if os.path.exists(os.path.join(self.path, ".import_error_contest")):
            logger.warning("Last attempt to import contest %s failed, I'm not "
                           "trying again. After fixing the error, delete the "
                           "file .import_error_contest", name)
            sys.exit(1)

        return False

    def user_has_changed(self):
        """See docstring in class UserLoader."""
        # This works as users are kept inside contest.yaml, so changing
        # them alters the last modified time of contest.yaml.
        # TODO Improve this.
        return self.contest_has_changed()

    def team_has_changed(self):
        """See docstring in class TeamLoader."""
        # This works as teams are kept inside contest.yaml, so changing
        # them alters the last modified time of contest.yaml.
        # TODO Improve this.
        return self.contest_has_changed()

    def task_has_changed(self):
        """See docstring in class TaskLoader."""
        name = os.path.split(self.path)[1]

        if (not os.path.exists(os.path.join(self.path, "task.yaml"))) and \
           (not os.path.exists(os.path.join(self.path, "..", name + ".yaml"))):
            logger.critical("File missing: \"task.yaml\"")
            sys.exit(1)

        # We first look for the yaml file inside the task folder,
        # and eventually fallback to a yaml file in its parent folder.
        try:
            conf = load_yaml_from_path(os.path.join(self.path, "task.yaml"))
        except OSError:
            conf = load_yaml_from_path(
                os.path.join(self.path, "..", name + ".yaml"))

        # If there is no .itime file, we assume that the task has changed
        if not os.path.exists(os.path.join(self.path, ".itime")):
            return True

        itime = getmtime(os.path.join(self.path, ".itime"))

        # Generate a task's list of files
        # Testcases
        files = []
        for filename in os.listdir(os.path.join(self.path, "input")):
            files.append(os.path.join(self.path, "input", filename))

        for filename in os.listdir(os.path.join(self.path, "output")):
            files.append(os.path.join(self.path, "output", filename))

        # Attachments
        if os.path.exists(os.path.join(self.path, "att")):
            for filename in os.listdir(os.path.join(self.path, "att")):
                files.append(os.path.join(self.path, "att", filename))

        # Score file
        files.append(os.path.join(self.path, "gen", "GEN"))

        # Statement
        files.append(os.path.join(self.path, "statement", "statement.pdf"))
        files.append(os.path.join(self.path, "testo", "testo.pdf"))
        for lang in LANGUAGE_MAP:
            files.append(os.path.join(self.path, "statement", "%s.pdf" % lang))
            files.append(os.path.join(self.path, "testo", "%s.pdf" % lang))

        # Managers
        files.append(os.path.join(self.path, "check", "checker"))
        files.append(os.path.join(self.path, "cor", "correttore"))
        files.append(os.path.join(self.path, "check", "manager"))
        files.append(os.path.join(self.path, "cor", "manager"))
        if not conf.get('output_only', False) and \
                os.path.isdir(os.path.join(self.path, "sol")):
            for lang in LANGUAGES:
                files.append(os.path.join(
                    self.path, "sol", "grader%s" % lang.source_extension))
            for other_filename in os.listdir(os.path.join(self.path, "sol")):
                if any(other_filename.endswith(header)
                       for header in HEADER_EXTS):
                    files.append(
                        os.path.join(self.path, "sol", other_filename))

        # Yaml
        files.append(os.path.join(self.path, "task.yaml"))
        files.append(os.path.join(self.path, "..", name + ".yaml"))

        # Check is any of the files have changed
        for fname in files:
            if os.path.exists(fname):
                if getmtime(fname) > itime:
                    return True

        if os.path.exists(os.path.join(self.path, ".import_error")):
            logger.warning("Last attempt to import task %s failed, I'm not "
                           "trying again. After fixing the error, delete the "
                           "file .import_error", name)
            sys.exit(1)

        return False
