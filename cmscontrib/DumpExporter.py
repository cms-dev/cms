#!/usr/bin/env python3

# Contest Management System - http://cms-dev.github.io/
# Copyright © 2010-2012 Giovanni Mascellani <mascellani@poisson.phc.unipi.it>
# Copyright © 2010-2018 Stefano Maggiolo <s.maggiolo@gmail.com>
# Copyright © 2010-2012 Matteo Boscariol <boscarim@hotmail.com>
# Copyright © 2013-2018 Luca Wehrstedt <luca.wehrstedt@gmail.com>
# Copyright © 2014 Luca Versari <veluca93@gmail.com>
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

"""This service exports every data that CMS knows. The process of
exporting and importing again should be idempotent.

"""

# We enable monkey patching to make many libraries gevent-friendly
# (for instance, urllib3, used by requests)
import gevent.monkey
gevent.monkey.patch_all()  # noqa

import argparse
import collections
import json
import logging
import os
import sys
import tarfile
import tempfile
from datetime import date

from sqlalchemy.orm import selectinload
from sqlalchemy.types import (
    Boolean,
    Integer,
    Float,
    String,
    Unicode,
    DateTime,
    Interval,
    Enum,
    TypeEngine,
)
from sqlalchemy.dialects.postgresql import ARRAY, CIDR, JSONB

from cms import rmtree, utf8_decoder
from cms.db import (
    version as model_version,
    Codename,
    Filename,
    FilenameSchema,
    FilenameSchemaArray,
    Digest,
    SessionGen,
    Contest,
    User,
    Task,
    Submission,
    UserTest,
    SubmissionResult,
    UserTestResult,
    Announcement,
    Participation,
    Base,
    FSObject,
    enumerate_files,
)
from cms.db.fsobject import LargeObject
from cmscommon.datetime import make_timestamp
from cmscommon.digest import Digester


logger = logging.getLogger(__name__)


def get_archive_info(file_name: str) -> dict:
    """Return information about the archive name.

    file_name: the file name of the archive to analyze.

    return: dictionary containing the following keys:
        "basename", "extension", "write_mode"

    """

    # TODO - This method doesn't seem to be a masterpiece in terms of
    # cleanness...
    ret = {"basename": "",
           "extension": "",
           "write_mode": "",
           }
    if not (file_name.endswith(".tar.gz")
            or file_name.endswith(".tar.bz2")
            or file_name.endswith(".tar")
            or file_name.endswith(".zip")):
        return ret

    if file_name.endswith(".tar"):
        ret["basename"] = os.path.basename(file_name[:-4])
        ret["extension"] = "tar"
        ret["write_mode"] = "w:"
    elif file_name.endswith(".tar.gz"):
        ret["basename"] = os.path.basename(file_name[:-7])
        ret["extension"] = "tar.gz"
        ret["write_mode"] = "w:gz"
    elif file_name.endswith(".tar.bz2"):
        ret["basename"] = os.path.basename(file_name[:-8])
        ret["extension"] = "tar.bz2"
        ret["write_mode"] = "w:bz2"
    elif file_name.endswith(".zip"):
        ret["basename"] = os.path.basename(file_name[:-4])
        ret["extension"] = "zip"
        ret["write_mode"] = ""

    return ret


def encode_value(type_: TypeEngine, value: object) -> object:
    """Encode a given value of a given type to a JSON-compatible form.

    type_: the SQLAlchemy type of the column that held the value.
    value: the value.

    return: the value, encoded as bool, int, float, string,
        list, dict or any other JSON-compatible format.

    """
    if value is None:
        return None
    elif isinstance(type_, (
            Boolean, Integer, Float, String, Unicode, Enum, JSONB, Codename,
            Filename, FilenameSchema, Digest)):
        return value
    elif isinstance(type_, DateTime):
        return make_timestamp(value)
    elif isinstance(type_, Interval):
        return value.total_seconds()
    elif isinstance(type_, (ARRAY, FilenameSchemaArray)):
        return list(encode_value(type_.item_type, item) for item in value)
    elif isinstance(type_, CIDR):
        return str(value)
    else:
        raise RuntimeError("Unknown SQLAlchemy column type: %s" % type_)


class DumpExporter:

    """This service exports every data that CMS knows. The process of
    exporting and importing again should be idempotent.

    """

    def __init__(
        self,
        contest_ids: list[int] | None,
        export_target: str,
        dump_files: bool,
        dump_model: bool,
        skip_generated: bool,
        skip_submissions: bool,
        skip_user_tests: bool,
        skip_users: bool,
    ):
        if contest_ids is None:
            with SessionGen() as session:
                contests: list[Contest] = session.query(Contest).all()
                self.contests_ids = [contest.id for contest in contests]
                if not skip_users:
                    users: list[User] = session.query(User).all()
                    self.users_ids = [user.id for user in users]
                else:
                    self.users_ids = []
                tasks: list[Task] = (
                    session.query(Task).filter(Task.contest_id.is_(None)).all()
                )
                self.tasks_ids = [task.id for task in tasks]
        else:
            self.contests_ids = contest_ids
            self.users_ids = []
            self.tasks_ids = []
        self.dump_files = dump_files
        self.dump_model = dump_model
        self.skip_generated = skip_generated
        self.skip_submissions = skip_submissions
        self.skip_user_tests = skip_user_tests
        self.skip_users = skip_users
        self.export_target = export_target

        # If target is not provided, we use the contest's name.
        if len(export_target) == 0:
            self.export_target = "dump_%s.tar.gz" % date.today().isoformat()
            logger.warning("export_target not given, using \"%s\"",
                           self.export_target)

        self._fso_meta: dict[str, tuple[int, str | None]] = {}

    def do_export(self):
        """Run the actual export code."""
        logger.info("Starting export.")

        export_dir = self.export_target
        archive_info = get_archive_info(self.export_target)

        if archive_info["write_mode"] != "":
            # We are able to write to this archive.
            if os.path.exists(self.export_target):
                logger.critical("The specified file already exists, "
                                "I won't overwrite it.")
                return False
            export_dir = os.path.join(tempfile.mkdtemp(),
                                      archive_info["basename"])

        logger.info("Creating dir structure.")
        try:
            os.mkdir(export_dir)
        except OSError:
            logger.critical("The specified directory already exists, "
                            "I won't overwrite it.")
            return False

        files_dir = os.path.join(export_dir, "files")
        descr_dir = os.path.join(export_dir, "descriptions")
        os.mkdir(files_dir)
        os.mkdir(descr_dir)

        with SessionGen() as session:
            # Export files.
            logger.info("Exporting files.")
            if self.dump_files:
                self._fso_meta = {
                    digest: (loid, desc)
                    for digest, loid, desc in session.query(
                        FSObject.digest,
                        FSObject.loid,
                        FSObject.description,
                    ).all()
                }
                seen_files: set[str] = set()
                for contest_id in self.contests_ids:
                    contest = Contest.get_from_id(contest_id, session)
                    files = enumerate_files(
                        session, contest,
                        skip_submissions=self.skip_submissions,
                        skip_user_tests=self.skip_user_tests,
                        skip_users=self.skip_users,
                        skip_generated=self.skip_generated)
                    for file_ in files:
                        if file_ in seen_files:
                            continue
                        seen_files.add(file_)
                        if not self.safe_get_file(file_,
                                                  os.path.join(files_dir,
                                                               file_),
                                                  os.path.join(descr_dir,
                                                               file_)):
                            return False

            # Export data in JSON format.
            if self.dump_model:
                logger.info("Exporting data to a JSON file.")

                preloaded = self._preload_model(session)

                # We use strings because they'll be the keys of a JSON
                # object
                self.ids: dict[object, str] = {}
                self.queue: collections.deque[Base] = collections.deque()

                data: dict[str, object] = dict()

                for cls, lst in [(Contest, self.contests_ids),
                                 (User, self.users_ids),
                                 (Task, self.tasks_ids)]:
                    for i in lst:
                        cls: type[Base]
                        obj = cls.get_from_id(i, session)
                        self.get_id(obj)

                # Specify the "root" of the data graph
                data["_objects"] = list(self.ids.values())

                while len(self.queue) > 0:
                    obj = self.queue.popleft()
                    data[self.ids[obj.sa_identity_key]] = \
                        self.export_object(obj)

                del preloaded

                data["_version"] = model_version

                destination = os.path.join(export_dir, "contest.json")
                with open(destination, "wt", encoding="utf-8") as fout:
                    json.dump(data, fout, indent=4, sort_keys=True)

        # If the admin requested export to file, we do that.
        if archive_info["write_mode"] != "":
            with tarfile.open(self.export_target,
                              archive_info["write_mode"]) as archive:
                archive.add(export_dir, arcname=archive_info["basename"])
            rmtree(export_dir)

        logger.info("Export finished.")

        return True

    def _preload_model(self, session) -> list:
        """Eager-load non-skipped ORM classes and their relationships to avoid
        per-object lazy-load queries during graph traversal.

        Returns the loaded object lists so SQLAlchemy's weak-value identity map
        retains all instances and eager-loaded relationships during export.
        """
        skipped_names = {"FSObject"}
        if self.skip_submissions or self.skip_users:
            skipped_names.update({
                "Submission", "File", "Token",
                "SubmissionResult", "Executable", "Evaluation",
            })
        if self.skip_user_tests or self.skip_users:
            skipped_names.update({
                "UserTest", "UserTestFile", "UserTestManager",
                "UserTestResult", "UserTestExecutable",
            })
        if self.skip_generated:
            skipped_names.update({
                "SubmissionResult", "Executable", "Evaluation",
                "UserTestResult", "UserTestExecutable",
            })
        if self.skip_users:
            skipped_names.update({
                "User", "Team", "Participation",
                "Announcement", "Question", "Message",
            })

        classes = [
            cls for cls in Base._decl_class_registry.values()
            if hasattr(cls, "__tablename__")
            and cls.__name__ not in skipped_names
        ]
        preloaded = []
        for cls in classes:
            opts = [
                selectinload(getattr(cls, prp.key))
                for prp in cls._rel_props
                if prp.mapper.class_.__name__ not in skipped_names
            ]
            preloaded.append(session.query(cls).options(*opts).all())
        return preloaded

    def get_id(self, obj: Base) -> str:
        obj_key = obj.sa_identity_key
        if obj_key not in self.ids:
            # We use strings because they'll be the keys of a JSON object
            self.ids[obj_key] = "%d" % len(self.ids)
            self.queue.append(obj)

        return self.ids[obj_key]

    def export_object(self, obj: Base):

        """Export the given object, returning a JSON-encodable dict.

        The returned dict will contain a "_class" item (the name of the
        class of the given object), an item for each column property
        (with a value properly translated to a JSON-compatible type)
        and an item for each relationship property (which will be an ID
        or a collection of IDs).

        The IDs used in the exported dict aren't related to the ones
        used in the DB: they are newly generated and their scope is
        limited to the exported file only. They are shared among all
        classes (that is, two objects can never share the same ID, even
        if they are of different classes).

        If, when exporting the relationship, we find an object without
        an ID we generate a new ID, assign it to the object and append
        the object to the queue of objects to export.

        The self.skip_submissions flag controls whether we export
        submissions (and all other objects that can be reached only by
        passing through a submission) or not.

        """

        cls = type(obj)

        data: dict[str, object] = {"_class": cls.__name__}

        for prp in cls._col_props:
            col, = prp.columns

            val = getattr(obj, prp.key)
            data[prp.key] = encode_value(col.type, val)

        for prp in cls._rel_props:
            other_cls = prp.mapper.class_

            # Skip submissions if requested
            if self.skip_submissions and other_cls is Submission:
                continue

            # Skip user_tests if requested
            if self.skip_user_tests and other_cls is UserTest:
                continue

            if self.skip_users:
                skip = False
                # User-related classes reachable from root
                for rel_class in [Participation, Submission, UserTest,
                                  Announcement]:
                    if other_cls is rel_class:
                        skip = True
                        break
                if skip:
                    continue

            # Skip generated data if requested
            if self.skip_generated and other_cls in (SubmissionResult,
                                                     UserTestResult):
                continue

            val = getattr(obj, prp.key)
            if val is None:
                data[prp.key] = None
            elif isinstance(val, other_cls):
                data[prp.key] = self.get_id(val)
            elif isinstance(val, list):
                # Shared users and teams must not pull in other contests.
                if other_cls is Participation:
                    val = [i for i in val
                           if i.contest_id in self.contests_ids]
                data[prp.key] = list(self.get_id(i) for i in val)
            elif isinstance(val, dict):
                data[prp.key] = \
                    dict((k, self.get_id(v)) for k, v in val.items())
            else:
                raise RuntimeError("Unknown SQLAlchemy relationship type: %s"
                                   % type(val))

        return data

    def safe_get_file(
        self, digest: str, path: str, descr_path: str | None = None
    ) -> bool:
        """Get file from FileCacher ensuring that the digest is
        correct.

        digest: the digest of the file to retrieve.
        path: the path where to save the file.
        descr_path: the path where to save the description.

        return: True if all ok, False if something wrong.

        """

        # TODO - Probably this method could be merged in FileCacher

        # First get the file by streaming directly from LargeObject
        meta = self._fso_meta.get(digest)
        if meta is None:
            logger.error("File %s could not be retrieved from database.",
                         digest)
            return False

        loid, desc = meta
        digester = Digester()
        chunk_size = 1024 * 1024
        try:
            with LargeObject(loid, mode="rb") as src, \
                    open(path, "wb") as dst:
                while True:
                    buf = src.read(chunk_size)
                    if not buf:
                        break
                    digester.update(buf)
                    dst.write(buf)
        except Exception:
            logger.error("File %s could not retrieved from file server.",
                         digest, exc_info=True)
            return False

        # Then check the digest
        calc_digest = digester.digest()
        if digest != calc_digest:
            logger.critical("File %s has wrong hash %s.",
                            digest, calc_digest)
            return False

        # If applicable, retrieve also the description
        if descr_path is not None:
            with open(descr_path, 'wt', encoding='utf-8') as fout:
                fout.write(desc)

        return True


def main():
    """Parse arguments and launch process."""
    parser = argparse.ArgumentParser(description="Exporter of CMS data.")
    parser.add_argument("-c", "--contest-ids", nargs="+", type=int,
                        metavar="contest_id", help="id of contest to export")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("-f", "--files", action="store_true",
                       help="only export files, ignore database structure")
    group.add_argument("-F", "--no-files", action="store_true",
                       help="only export database structure, ignore files")
    parser.add_argument("-G", "--no-generated", action="store_true",
                        help="don't export data and files that can be "
                             "automatically generated")
    parser.add_argument("-S", "--no-submissions", action="store_true",
                        help="don't export submissions")
    parser.add_argument("-U", "--no-user-tests", action="store_true",
                        help="don't export user tests")
    parser.add_argument("-X", "--no-users", action="store_true",
                        help="don't export users")
    parser.add_argument("export_target", action="store",
                        type=utf8_decoder, nargs='?', default="",
                        help="target directory or archive for export")

    args = parser.parse_args()

    exporter = DumpExporter(contest_ids=args.contest_ids,
                            export_target=args.export_target,
                            dump_files=not args.no_files,
                            dump_model=not args.files,
                            skip_generated=args.no_generated,
                            skip_submissions=args.no_submissions,
                            skip_user_tests=args.no_user_tests,
                            skip_users=args.no_users)
    success = exporter.do_export()
    return 0 if success is True else 1


if __name__ == "__main__":
    sys.exit(main())
