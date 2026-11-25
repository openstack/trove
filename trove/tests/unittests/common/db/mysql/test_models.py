# Copyright 2026 PS Cloud Services
# All Rights Reserved.
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.
#

from trove.tests.unittests import trove_testtools

from trove.common.db.mysql.models import MySQLSchema


class TestMySQLSchema(trove_testtools.TestCase):

    def setUp(self):
        super().setUp()
        self.schema = MySQLSchema(name='test')

    def test_valid_schema_names(self):
        valid = [
            'abc',
            'ABC',
            '1',
            '12345',
            'abc123',
            'abc_def',
            'abc-def',
            'ABC_123-xyz',
            'abc def',
            'abc   def',
            'a!"#$%&\'()*+,-./:;<=>?@[\\]^_{|}~',
            'база123',
            'money€¥₸',
            'tech©®™',
            'math∞√∑≠',
        ]
        for name in valid:
            self.assertTrue(
                self.schema._is_valid_schema_name(name),
                msg=f"'{name}'",
            )

    def test_invalid_schema_names(self):
        invalid = [
            '',
            ' ',
            'abc ',
            'abc def ',
            '1 ',
            'abc\n',
            'abc\t',
            'abc\v',
            'abc\r',
            '\U0001F60D',
            'test\U0001F60D',
        ]
        for name in invalid:
            self.assertFalse(
                self.schema._is_valid_schema_name(name),
                msg=f"'{name}'",
            )
