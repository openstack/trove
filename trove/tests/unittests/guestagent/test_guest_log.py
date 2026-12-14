# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License. You may obtain
# a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
# License for the specific language governing permissions and limitations
# under the License.

import os
import shutil
import tempfile
from unittest import mock

from trove.common import exception
from trove.guestagent.common import operating_system
from trove.guestagent import guest_log
from trove.tests.unittests import trove_testtools


class GuestLogSymlinkTest(trove_testtools.TestCase):

    def setUp(self):
        super(GuestLogSymlinkTest, self).setUp()
        self.tmpdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmpdir)
        self.log_file = os.path.join(self.tmpdir, 'general.log')
        self.secret = os.path.join(self.tmpdir, 'secret')
        with open(self.secret, 'w') as f:
            f.write('secret\n')

    def _make_log(self):
        with mock.patch.object(guest_log.operating_system,
                               'set_owner_mode_nofollow'):
            return guest_log.GuestLog(
                mock.MagicMock(), 'general', guest_log.LogType.USER,
                1001, self.log_file, True)

    @mock.patch.object(guest_log.operating_system,
                       'set_owner_mode_nofollow')
    def test_regular_file(self, mock_chmod):
        with open(self.log_file, 'w') as f:
            f.write('hello\n')
        log = self._make_log()
        log._published_size = 0
        log._update_details()
        self.assertEqual(6, log._size)

    @mock.patch.object(guest_log.operating_system,
                       'set_owner_mode_nofollow')
    def test_symlink_is_ignored(self, mock_chmod):
        os.symlink(self.secret, self.log_file)
        log = self._make_log()
        log._published_size = 0
        log._update_details()
        self.assertEqual(0, log._size)
        mock_chmod.assert_not_called()

    def test_symlink_is_not_published(self):
        os.symlink(self.secret, self.log_file)
        log = self._make_log()
        log._published_size = 0
        self.assertRaises(RuntimeError, log.publish_log)

    def test_open_log_file_does_not_follow_symlink(self):
        os.symlink(self.secret, self.log_file)
        log = self._make_log()
        self.assertRaises(OSError, log._open_log_file)


class SetOwnerModeNofollowTest(trove_testtools.TestCase):
    """Run the root helper's script for real, without sudo."""

    def setUp(self):
        super(SetOwnerModeNofollowTest, self).setUp()
        self.tmpdir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmpdir)
        self.target = os.path.join(self.tmpdir, 'target')
        with open(self.target, 'w') as f:
            f.write('secret\n')
        os.chmod(self.target, 0o600)

    def _run(self, path, **kwargs):
        real_execute = guest_log.utils.execute_with_timeout

        def execute(*args, **kw):
            kw.pop('run_as_root', None)
            kw.pop('root_helper', None)
            return real_execute(*args, **kw)

        with mock.patch.object(operating_system.utils,
                               'execute_with_timeout', side_effect=execute):
            operating_system.set_owner_mode_nofollow(path, **kwargs)

    def test_adds_mode_to_regular_file(self):
        self._run(self.target, add_mode=0o044)
        self.assertEqual(0o644, os.stat(self.target).st_mode & 0o777)

    def test_does_not_follow_symlink(self):
        link = os.path.join(self.tmpdir, 'link')
        os.symlink(self.target, link)
        self.assertRaises(exception.ProcessExecutionError,
                          self._run, link, add_mode=0o044)
        self.assertEqual(0o600, os.stat(self.target).st_mode & 0o777)

    def test_does_not_follow_symlinked_directory(self):
        linkdir = os.path.join(self.tmpdir, 'linkdir')
        os.symlink(self.tmpdir, linkdir)
        self.assertRaises(exception.ProcessExecutionError,
                          self._run, os.path.join(linkdir, 'target'),
                          add_mode=0o044)
        self.assertEqual(0o600, os.stat(self.target).st_mode & 0o777)

    def test_create_replaces_symlink(self):
        link = os.path.join(self.tmpdir, 'link')
        os.symlink(self.target, link)
        self._run(link, add_mode=0o044, create=True)
        self.assertFalse(os.path.islink(link))
        self.assertEqual(0, os.path.getsize(link))
        self.assertEqual(0o600, os.stat(self.target).st_mode & 0o777)


class WriteFileAsRootNofollowTest(trove_testtools.TestCase):
    """Run _write_file_as_root's commands for real, without sudo."""

    def setUp(self):
        super(WriteFileAsRootNofollowTest, self).setUp()
        self.tmpdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmpdir)
        self.target = os.path.join(self.tmpdir, 'target')
        with open(self.target, 'w') as f:
            f.write('original\n')

    def _write(self, path, data):
        real_execute = operating_system.utils.execute_with_timeout

        def execute(*args, **kw):
            kw.pop('run_as_root', None)
            kw.pop('root_helper', None)
            return real_execute(*args, **kw)

        with mock.patch.object(operating_system.utils,
                               'execute_with_timeout', side_effect=execute):
            operating_system.write_file(path, data, as_root=True)

    def test_rewrites_regular_file_in_place(self):
        os.chmod(self.target, 0o640)
        inode = os.stat(self.target).st_ino
        self._write(self.target, 'new')
        with open(self.target) as f:
            self.assertEqual('new', f.read())
        self.assertEqual(inode, os.stat(self.target).st_ino)
        self.assertEqual(0o640, os.stat(self.target).st_mode & 0o777)

    def test_replaces_symlink(self):
        link = os.path.join(self.tmpdir, 'link')
        os.symlink(self.target, link)
        self._write(link, 'new')
        self.assertFalse(os.path.islink(link))
        with open(link) as f:
            self.assertEqual('new', f.read())
        with open(self.target) as f:
            self.assertEqual('original\n', f.read())

    def test_creates_missing_file(self):
        path = os.path.join(self.tmpdir, 'missing')
        self._write(path, 'new')
        with open(path) as f:
            self.assertEqual('new', f.read())
