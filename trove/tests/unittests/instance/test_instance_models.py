#    Copyright 2014 Rackspace Hosting
#    Copyright 2014 Hewlett-Packard Development Company, L.P.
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
import json
import uuid

from unittest.mock import Mock
from unittest.mock import patch
from unittest.mock import PropertyMock

from novaclient import exceptions as nova_exceptions
import oslo_messaging as messaging

from trove.backup import models as backup_models
from trove.common import cfg
from trove.common import clients
from trove.common import constants
from trove.common import exception
from trove.common import neutron
from trove.common import timeutils
from trove.datastore import models as datastore_models
from trove.instance import models
from trove.instance.models import DBInstance
from trove.instance.models import DBInstanceFault
from trove.instance.models import DetailInstance
from trove.instance.models import Instance
from trove.instance.models import instance_encryption_key_cache
from trove.instance.models import InstanceServiceStatus
from trove.instance.models import InstanceStatus
from trove.instance.models import SimpleInstance
from trove.instance.service_status import ServiceStatuses
from trove.instance.tasks import InstanceTasks
from trove.taskmanager import api as task_api
from trove.tests.fakes import nova
from trove.tests.unittests import trove_testtools

CONF = cfg.CONF


class SimpleInstanceTest(trove_testtools.TestCase):

    def setUp(self):
        super(SimpleInstanceTest, self).setUp()
        self.context = trove_testtools.TroveTestContext(self, is_admin=True)
        db_info = DBInstance(
            InstanceTasks.BUILDING, name="TestInstance")
        self.instance = SimpleInstance(
            None, db_info, InstanceServiceStatus(
                ServiceStatuses.BUILDING), ds_version=Mock(), ds=Mock(),
            locality='affinity')
        self.instance.context = self.context
        db_info.addresses = [{
            'type': 'private',
            'address': '123.123.123.123',
            'network': 'net-id-private'}, {
            'type': 'private',
            'address': '10.123.123.123',
            'network': 'net-id-private'}, {
            'type': 'public',
            'address': '15.123.123.123',
            'network': 'net-id-public'}]

        self.orig_ip_regex = CONF.ip_regex
        self.orig_black_list_regex = CONF.black_list_regex

    def tearDown(self):
        super(SimpleInstanceTest, self).tearDown()
        CONF.ip_start = None
        CONF.management_networks = []
        CONF.ip_regex = self.orig_ip_regex
        CONF.black_list_regex = self.orig_black_list_regex

        neutron.reset_management_networks()

    def test_get_root_on_create(self):
        root_on_create_val = Instance.get_root_on_create(
            'redis')
        self.assertFalse(root_on_create_val)

    def test_filter_ips_white_list(self):
        CONF.ip_regex = '^(15.|123.)'
        CONF.black_list_regex = '^10.123.123.*'
        ip = self.instance.get_visible_ip_addresses()
        self.assertEqual(2, len(ip))
        self.assertIn('123.123.123.123', ip[0].get('address'))
        self.assertIn('15.123.123.123', ip[1].get('address'))

    def test_filter_ips_black_list(self):
        CONF.ip_regex = '.*'
        CONF.black_list_regex = '^10.123.123.*'
        ip = self.instance.get_visible_ip_addresses()
        self.assertEqual(2, len(ip))
        self.assertNotIn('10.123.123.123', ip)

    def test_locality(self):
        self.assertEqual('affinity', self.instance.locality)

    def test_fault(self):
        fault_message = 'Error'
        fault_details = 'details'
        fault_date = 'now'
        temp_fault = Mock()
        temp_fault.message = fault_message
        temp_fault.details = fault_details
        temp_fault.updated = fault_date
        fault_mock = Mock(return_value=temp_fault)
        with patch.object(DBInstanceFault, 'find_by', fault_mock):
            fault = self.instance.fault
            self.assertEqual(fault_message, fault.message)
            self.assertEqual(fault_details, fault.details)
            self.assertEqual(fault_date, fault.updated)


class BaseInstanceTest(trove_testtools.TestCase):

    def setUp(self):
        super(BaseInstanceTest, self).setUp()
        db_info = Mock(
            id='instance-id', tenant_id='tenant-id',
            datastore_version_id=None)
        self.instance = models.BaseInstance(None, db_info, Mock(), None)
        self.instance.db_info.addresses = [
            {
                'address': '192.0.2.10',
                'type': 'private',
                'network': 'user-network',
            },
            {
                'address': '198.51.100.10',
                'type': 'public',
            },
        ]
        self.instance._neutron_client = Mock()

        CONF.set_override('management_networks', ['management-network'])
        CONF.set_override('network_isolation', True, group='network')
        self.addCleanup(CONF.clear_override, 'management_networks')
        self.addCleanup(
            CONF.clear_override, 'network_isolation', group='network')

    @patch.object(models, 'get_instance_encryption_key', return_value=None)
    @patch.object(models.BaseInstance, 'datastore_repl_strategy',
                  new_callable=PropertyMock, return_value='repl-strategy')
    @patch.object(models.BaseInstance, 'datastore_registry_ext',
                  new_callable=PropertyMock, return_value='registry-ext')
    def test_get_injected_files_with_network_isolation(
            self, mock_registry_ext, mock_repl_strategy,
            mock_get_encryption_key):
        self.instance.neutron_client.list_ports.return_value = {
            'ports': [
                {'id': 'user-port', 'network_id': 'user-network'},
            ]
        }
        self.instance.neutron_client.show_port.return_value = {
            'port': {
                'mac_address': '00:00:00:00:00:01',
                'fixed_ips': [{
                    'subnet_id': 'user-subnet',
                    'ip_address': '192.0.2.10',
                }],
            }
        }
        self.instance.neutron_client.show_subnet.return_value = {
            'subnet': {
                'ip_version': 4,
                'cidr': '192.0.2.0/24',
                'gateway_ip': '192.0.2.1',
                'host_routes': [],
            }
        }

        files = self.instance.get_injected_files('mysql', '8.0')

        self.assertEqual(
            {
                'mac_address': '00:00:00:00:00:01',
                'ipv4_address': '192.0.2.10',
                'ipv4_cidr': '192.0.2.0/24',
                'ipv4_gateway': '192.0.2.1',
                'ipv4_host_routes': [],
            },
            json.loads(files[constants.ETH1_CONFIG_PATH])
        )
        self.assertEqual(
            {
                'bridge': 'none',
                'ip-forward': False,
                'iptables': False,
            },
            json.loads(files['/etc/docker/daemon.json'])
        )
        self.instance.neutron_client.list_ports.assert_called_once_with(
            name='trove-instance-id',
            network_id='user-network')
        self.instance.neutron_client.show_port.assert_called_once_with(
            'user-port')


class InstanceQueueCleanupTest(trove_testtools.TestCase):

    def setUp(self):
        super(InstanceQueueCleanupTest, self).setUp()
        db_info = Mock(id='instance-id', compute_instance_id='server-id',
                       datastore_version_id=None)
        self.instance = models.BaseInstance(None, db_info, Mock(), None)
        self.instance._guest = Mock()
        self.instance._nova_client = Mock()
        self.instance._neutron_client = Mock()
        self.instance._neutron_client.list_ports.return_value = {'ports': []}
        self.instance._neutron_client.list_security_groups.return_value = {
            'security_groups': []}
        self.instance._volume_client = Mock()
        self.instance._volume_client.volumes.list.return_value = []
        self.instance._server_group_loaded = True
        self.instance.server_status_matches = Mock(return_value=False)
        self.notification = Mock()
        self.patch(models.notification, 'TroveInstanceDelete',
                   self.notification)

    def test_delete_queues_after_server_removal(self):
        self.instance.nova_client.servers.get.side_effect = [
            self.instance.server, nova_exceptions.NotFound(404)]

        self.instance._delete_resources(timeutils.utcnow())

        self.instance.guest.delete_queues.assert_called_once()

    def test_delete_queues_when_server_already_missing(self):
        self.instance.nova_client.servers.get.side_effect = (
            nova_exceptions.NotFound(404))

        self.instance._delete_resources(timeutils.utcnow())

        self.instance.guest.delete_queues.assert_called_once()

    def test_delete_queues_when_server_not_created(self):
        self.instance.db_info.compute_instance_id = None

        self.instance._delete_resources(timeutils.utcnow())

        self.instance.guest.delete_queues.assert_called_once()

    def test_keep_queues_when_server_removal_times_out(self):
        with patch.object(models.utils, 'poll_until',
                          side_effect=exception.PollTimeOut):
            self.instance._delete_resources(timeutils.utcnow())

        self.instance.guest.delete_queues.assert_not_called()

    def test_keep_queues_when_nova_unavailable(self):
        self.instance.nova_client.servers.get.side_effect = (
            nova_exceptions.ClientException(503))

        self.instance._delete_resources(timeutils.utcnow())

        self.instance.guest.delete_queues.assert_not_called()

    def test_continue_deletion_when_queue_cleanup_fails(self):
        self.instance.nova_client.servers.get.side_effect = (
            nova_exceptions.NotFound(404))
        self.instance.guest.delete_queues.side_effect = (
            messaging.MessageDeliveryFailure('RabbitMQ unavailable'))

        self.instance._delete_resources(timeutils.utcnow())

        self.instance.guest.delete_queues.assert_called_once()
        self.notification.return_value.notify.assert_called_once()


class CreateInstanceTest(trove_testtools.TestCase):

    @patch.object(task_api.API, 'get_client', Mock(return_value=Mock()))
    def setUp(self):
        self.context = trove_testtools.TroveTestContext(self, is_admin=True)
        self.name = "name"
        self.flavor_id = 5
        self.image_id = "UUID"
        self.databases = []
        self.users = []
        self.datastore = datastore_models.DBDatastore.create(
            id=str(uuid.uuid4()),
            name='mysql' + str(uuid.uuid4()),
        )
        self.datastore_version = (
            datastore_models.DBDatastoreVersion.create(
                id=str(uuid.uuid4()),
                datastore_id=self.datastore.id,
                name="5.5" + str(uuid.uuid4()),
                manager="mysql",
                image_id="image_id",
                packages="",
                registry_ext="registry_ext",
                repl_strategy="repl_strategy",
                active=True))
        self.volume_size = 1
        self.az = "az"
        self.nics = None
        self.configuration = None
        self.tenant_id = "UUID"
        self.datastore_version_id = str(uuid.uuid4())

        self.db_info = DBInstance.create(
            name=self.name, flavor_id=self.flavor_id,
            tenant_id=self.tenant_id,
            volume_size=self.volume_size,
            datastore_version_id=self.datastore_version.id,
            task_status=InstanceTasks.BUILDING,
            configuration_id=self.configuration
        )

        self.backup_name = "name"
        self.descr = None
        self.backup_state = backup_models.BackupState.COMPLETED
        self.instance_id = self.db_info.id
        self.parent_id = None
        self.deleted = False

        self.backup = backup_models.DBBackup.create(
            name=self.backup_name,
            description=self.descr,
            tenant_id=self.tenant_id,
            state=self.backup_state,
            instance_id=self.instance_id,
            parent_id=self.parent_id,
            datastore_version_id=self.datastore_version.id,
            deleted=False
        )
        self.backup_id = self.backup.id

        self.orig_client = clients.create_nova_client
        clients.create_nova_client = nova.fake_create_nova_client

        self.orig_api = task_api.API(self.context).create_instance
        task_api.API(self.context).create_instance = Mock()
        self.run_with_quotas = models.run_with_quotas
        models.run_with_quotas = Mock()
        self.check = backup_models.DBBackup.check_swift_object_exist
        backup_models.DBBackup.check_swift_object_exist = Mock(
            return_value=True)
        self.locality = 'affinity'

        self.swift_verify_patch = patch.object(models.Backup,
                                               'verify_swift_auth_token')
        self.addCleanup(self.swift_verify_patch.stop)
        self.swift_verify_patch.start()

        super(CreateInstanceTest, self).setUp()

    @patch.object(task_api.API, 'get_client', Mock(return_value=Mock()))
    def tearDown(self):
        self.db_info.delete()
        self.backup.delete()
        self.datastore.delete()
        self.datastore_version.delete()
        clients.create_nova_client = self.orig_client
        task_api.API(self.context).create_instance = self.orig_api
        models.run_with_quotas = self.run_with_quotas
        backup_models.DBBackup.check_swift_object_exist = self.check
        self.backup.delete()
        self.db_info.delete()
        super(CreateInstanceTest, self).tearDown()

    def test_exception_on_invalid_backup_size(self):
        self.backup.size = 1.1
        self.backup.save()
        self.assertEqual(self.backup.id, self.backup_id)
        exc = self.assertRaises(
            exception.BackupTooLarge, models.Instance.create,
            self.context, self.name, self.flavor_id,
            self.image_id, self.databases, self.users,
            self.datastore, self.datastore_version,
            self.volume_size, self.backup_id,
            self.az, self.nics, self.configuration
        )
        self.assertIn("Backup is too large for "
                      "given flavor or volume.", str(exc))

    def test_can_restore_from_backup_with_almost_equal_size(self):
        # target size equals to "1Gb"
        self.backup.size = 0.99
        self.backup.save()
        instance = models.Instance.create(
            self.context, self.name, self.flavor_id,
            self.image_id, self.databases, self.users,
            self.datastore, self.datastore_version,
            self.volume_size, self.backup_id,
            self.az, self.nics, self.configuration)
        self.assertIsNotNone(instance)

    def test_can_instantiate_with_locality(self):
        # make sure the backup will fit
        self.backup.size = 0.2
        self.backup.save()
        instance = models.Instance.create(
            self.context, self.name, self.flavor_id,
            self.image_id, self.databases, self.users,
            self.datastore, self.datastore_version,
            self.volume_size, self.backup_id,
            self.az, self.nics, self.configuration,
            locality=self.locality)
        self.assertIsNotNone(instance)

    def test_exception_on_configuration_datastore_version_mismatch(self):
        configuration = models.Configuration.create(
            "configuration",
            "",
            self.tenant_id,
            self.datastore,
            # some random datastore version id
            str(uuid.uuid4()),
        )

        self.addCleanup(configuration.delete)

        exc = self.assertRaises(
            exception.ConfigurationDatastoreNotMatchInstance,
            models.Instance.create,
            self.context, self.name, self.flavor_id,
            self.image_id, self.databases, self.users,
            self.datastore, self.datastore_version,
            self.volume_size, None,
            self.az, self.nics, configuration.id
        )

        self.assertIn(
            "Datastore Version on Configuration",
            str(exc)
        )

    def test_no_exception_on_configuration_datastore_version_match(self):
        configuration = models.Configuration.create(
            "configuration",
            "",
            self.tenant_id,
            self.datastore,
            self.datastore_version.id,
        )

        self.addCleanup(configuration.delete)

        models.Instance.create(
            self.context, self.name, self.flavor_id,
            self.image_id, self.databases, self.users,
            self.datastore, self.datastore_version,
            self.volume_size, None,
            self.az, self.nics, configuration.id
        )


class TestInstanceUpgrade(trove_testtools.TestCase):

    def setUp(self):
        self.context = trove_testtools.TroveTestContext(self, is_admin=True)

        self.datastore = datastore_models.DBDatastore.create(
            id=str(uuid.uuid4()),
            name='test' + str(uuid.uuid4()),
            default_version_id=str(uuid.uuid4()))

        self.datastore_version1 = datastore_models.DBDatastoreVersion.create(
            id=self.datastore.default_version_id,
            name='name' + str(uuid.uuid4()),
            image_id='old_image',
            packages=str(uuid.uuid4()),
            datastore_id=self.datastore.id,
            manager='test',
            registry_ext="registry_ext",
            repl_strategy="repl_strategy",
            active=1)

        self.datastore_version2 = datastore_models.DBDatastoreVersion.create(
            id=str(uuid.uuid4()),
            name='name' + str(uuid.uuid4()),
            image_id='new_image',
            packages=str(uuid.uuid4()),
            datastore_id=self.datastore.id,
            manager='test',
            registry_ext="registry_ext",
            repl_strategy="repl_strategy",
            active=1)

        self.safe_nova_client = clients.create_nova_client
        clients.create_nova_client = nova.fake_create_nova_client
        super(TestInstanceUpgrade, self).setUp()

    def tearDown(self):
        self.datastore.delete()
        self.datastore_version1.delete()
        self.datastore_version2.delete()
        clients.create_nova_client = self.safe_nova_client
        super(TestInstanceUpgrade, self).tearDown()

    @patch('trove.common.clients.create_neutron_client')
    @patch.object(task_api.API, 'get_client', Mock(return_value=Mock()))
    @patch.object(task_api.API, 'upgrade')
    @patch('trove.tests.fakes.nova.LOG')
    def test_upgrade(self, mock_logging, task_upgrade, mock_neutron_client):
        instance_model = DBInstance(
            InstanceTasks.NONE,
            id=str(uuid.uuid4()),
            name="TestUpgradeInstance",
            datastore_version_id=self.datastore_version1.id)
        instance_model.set_task_status(InstanceTasks.NONE)
        instance_model.save()
        instance_status = InstanceServiceStatus(
            ServiceStatuses.RUNNING,
            id=str(uuid.uuid4()),
            instance_id=instance_model.id)
        instance_status.save()
        self.assertIsNotNone(instance_model)
        instance = models.load_instance(models.Instance, self.context,
                                        instance_model.id)

        try:
            instance.upgrade(self.datastore_version2)

            self.assertEqual(self.datastore_version2.id,
                             instance.db_info.datastore_version_id)
            self.assertEqual(InstanceTasks.UPGRADING,
                             instance.db_info.task_status)
            self.assertTrue(task_upgrade.called)
        finally:
            instance_status.delete()
            instance_model.delete()


class TestReplication(trove_testtools.TestCase):

    def setUp(self):

        self.datastore = datastore_models.DBDatastore.create(
            id=str(uuid.uuid4()),
            name='name' + str(uuid.uuid4()),
            default_version_id=str(uuid.uuid4()))

        self.datastore_version = datastore_models.DBDatastoreVersion.create(
            id=self.datastore.default_version_id,
            name='name' + str(uuid.uuid4()),
            image_id=str(uuid.uuid4()),
            packages=str(uuid.uuid4()),
            datastore_id=self.datastore.id,
            manager='mysql',
            registry_ext="registry_ext",
            repl_strategy="repl_strategy",
            active=1)

        self.databases = []

        self.users = []

        self.master = DBInstance(
            InstanceTasks.NONE,
            id=str(uuid.uuid4()),
            name="TestMasterInstance",
            datastore_version_id=self.datastore_version.id,
            flavor_id=str(uuid.uuid4()),
            volume_size=2)
        self.master.set_task_status(InstanceTasks.NONE)
        self.master.save()
        self.master_status = InstanceServiceStatus(
            ServiceStatuses.RUNNING,
            id=str(uuid.uuid4()),
            instance_id=self.master.id)
        self.master_status.save()

        self.safe_nova_client = clients.create_nova_client
        clients.create_nova_client = nova.fake_create_nova_client

        self.swift_verify_patch = patch.object(models.Backup,
                                               'verify_swift_auth_token')
        self.addCleanup(self.swift_verify_patch.stop)
        self.swift_verify_patch.start()

        super(TestReplication, self).setUp()

    def tearDown(self):
        self.master.delete()
        self.master_status.delete()
        self.datastore.delete()
        self.datastore_version.delete()
        clients.create_nova_client = self.safe_nova_client
        super(TestReplication, self).tearDown()

    @patch('trove.instance.models.LOG')
    def test_replica_with_invalid_slave_of_id(self, mock_logging):
        self.assertRaises(exception.NotFound,
                          Instance.create,
                          None, 'name', 1, "UUID", [], [], self.datastore,
                          self.datastore_version, 2,
                          None, slave_of_id=str(uuid.uuid4()))


class TestInstanceActionValidation(trove_testtools.TestCase):

    def setUp(self):
        super(TestInstanceActionValidation, self).setUp()
        self.context = trove_testtools.TroveTestContext(self)
        self.db_info = Mock(
            id='instance-id',
            cluster_id=None,
            datastore_version_id=None,
            server_status='ACTIVE',
            task_status=InstanceTasks.NONE,
        )
        self.service_status = InstanceServiceStatus(
            ServiceStatuses.FAILED_TIMEOUT_GUESTAGENT)
        self.instance = Instance(
            self.context, self.db_info, Mock(), self.service_status)

    @patch.object(backup_models.Backup, 'running', return_value=False)
    def test_validation_reports_datastore_service_status(
            self, mock_backup_running):
        with patch.object(models, 'LOG') as mock_log:
            error = self.assertRaises(
                exception.UnprocessableEntity,
                self.instance.validate_can_perform_action)

        self.assertIn(
            '(datastore service status was guestagent error)', str(error))
        mock_backup_running.assert_not_called()
        mock_log.error.assert_called_once()

    @patch.object(backup_models.Backup, 'running', return_value=False)
    def test_validation_allows_additional_service_status(
            self, mock_backup_running):
        self.instance.validate_can_perform_action(
            allowed_service_statuses=(
                ServiceStatuses.FAILED_TIMEOUT_GUESTAGENT,
            )
        )

        mock_backup_running.assert_called_once_with(self.instance.id)

    def test_restart_validation_allows_guestagent_timeout_status(self):
        with patch.object(
                self.instance, 'validate_can_perform_action') as mock_validate:
            self.instance.validate_can_perform_restart()

        mock_validate.assert_called_once_with(
            allowed_service_statuses=(
                ServiceStatuses.FAILED_TIMEOUT_GUESTAGENT,
            )
        )

    def test_restart_uses_restart_validation(self):
        with (
            patch.object(self.instance, 'validate_can_perform_restart')
            as mock_validate,
            patch.object(self.instance, 'update_db') as mock_update_db,
            patch.object(self.instance, 'set_servicestatus_restart')
            as mock_set_restart,
            patch.object(task_api, 'API') as mock_task_api,
        ):
            self.instance.restart()

        mock_validate.assert_called_once_with()
        mock_update_db.assert_called_once_with(
            task_status=InstanceTasks.REBOOTING)
        mock_set_restart.assert_called_once_with()
        mock_task_api.return_value.restart.assert_called_once_with(
            self.instance.id)

    @patch.object(models, 'load_simple_instance_addresses')
    @patch.object(models, 'load_simple_instance_server_status')
    @patch.object(InstanceServiceStatus, 'find_by')
    @patch.object(models, 'get_db_info')
    @patch.object(models, 'LOG')
    def test_action_load_uses_expired_heartbeat_status(
            self, mock_log, mock_get_db_info, mock_find_status,
            mock_load_server_status, mock_load_addresses):
        service_status = InstanceServiceStatus(ServiceStatuses.HEALTHY)
        service_status.is_uptodate = Mock(return_value=False)
        service_status.save = Mock()
        mock_get_db_info.return_value = self.db_info
        mock_find_status.return_value = service_status

        instance = models.load_instance(
            Instance, self.context, self.db_info.id)

        self.assertEqual(
            ServiceStatuses.FAILED_TIMEOUT_GUESTAGENT,
            instance.datastore_status.status)
        service_status.save.assert_not_called()
        mock_log.warning.assert_called_once()


def trivial_key_function(id):
    return id * id


class TestInstanceKeyCaching(trove_testtools.TestCase):

    def setUp(self):
        super(TestInstanceKeyCaching, self).setUp()

    def tearDown(self):
        super(TestInstanceKeyCaching, self).tearDown()

    def test_basic_caching(self):
        keycache = instance_encryption_key_cache(trivial_key_function, 5)
        self.assertEqual(keycache[5], 25)
        self.assertEqual(keycache[5], 25)
        self.assertEqual(keycache[25], 625)

    def test_caching(self):
        keyfn = Mock(return_value=123)
        keycache = instance_encryption_key_cache(keyfn, 5)
        self.assertEqual(keycache[5], 123)
        self.assertEqual(keyfn.call_count, 1)
        self.assertEqual(keycache[5], 123)
        self.assertEqual(keyfn.call_count, 1)
        self.assertEqual(keycache[6], 123)
        self.assertEqual(keyfn.call_count, 2)
        self.assertEqual(keycache[7], 123)
        self.assertEqual(keyfn.call_count, 3)
        self.assertEqual(keycache[8], 123)
        self.assertEqual(keyfn.call_count, 4)
        self.assertEqual(keycache[9], 123)
        self.assertEqual(keyfn.call_count, 5)
        self.assertEqual(keycache[10], 123)
        self.assertEqual(keyfn.call_count, 6)
        self.assertEqual(keycache[10], 123)
        self.assertEqual(keyfn.call_count, 6)
        self.assertEqual(keycache[5], 123)
        self.assertEqual(keyfn.call_count, 7)

    # BUG(1650518): Cleanup in the Pike release
    def test_not_caching_none(self):
        keyfn = Mock(return_value=None)
        keycache = instance_encryption_key_cache(keyfn, 5)
        self.assertIsNone(keycache[30])
        self.assertEqual(keyfn.call_count, 1)
        self.assertIsNone(keycache[30])
        self.assertEqual(keyfn.call_count, 2)


class TestDetailInstance(trove_testtools.TestCase):
    def setUp(self):
        super(TestDetailInstance, self).setUp()
        self.context = trove_testtools.TroveTestContext(self)
        db_info = DBInstance(
            InstanceTasks.NONE, name="TestInstance")
        db_info.id = '1'
        db_info.datastore_version_id = None
        db_info.server_status = 'ACTIVE'
        self.instance = DetailInstance(
            self.context, db_info, InstanceServiceStatus(
                ServiceStatuses.HEALTHY))
        self.instance.context = self.context

        self.backup_running_patcher = patch.object(
            backup_models.Backup,
            'running',
            Mock(return_value=False)
        )
        self.backup_running_patcher.start()
        self.addCleanup(self.backup_running_patcher.stop)

        self.guest_client_patcher = patch(
            'trove.common.clients.create_guest_client'
        )
        self.guest_client_mock = self.guest_client_patcher.start()
        self.addCleanup(self.guest_client_patcher.stop)

    def tearDown(self):
        super(TestDetailInstance, self).tearDown()

    def test_load_guest_info_used_percent(self):
        client = Mock()
        client.get_volume_info.return_value = {
            'total_blocks': 249195, 'free_blocks': 229099,
            'avail_blocks': 211896, 'total': 0.95, 'used': 0.08
        }
        self.guest_client_mock.return_value = client

        instance = models.load_guest_info(self.instance, self.context, None)
        self.assertEqual(instance.volume_used_percent, 8.66)

    def test_load_guest_info_mgr_extra_info(self):
        client = Mock()
        client.get_volume_info.return_value = {
            'used': 0.01,
            'total': 1,
            'mgr_extra_info': {'test': 'value'}
        }
        self.guest_client_mock.return_value = client

        instance = models.load_guest_info(self.instance, self.context, None)
        self.assertEqual(instance.mgr_extra_info['test'], 'value')

    def test_load_guest_info_backwards_compat(self):
        client = Mock()
        client.get_volume_info.return_value = {
            'block_size': 4096, 'total_blocks': 249195, 'free_blocks': 229099,
            'total': 0.95, 'free': 938389504, 'used': 0.08
        }
        self.guest_client_mock.return_value = client

        instance = models.load_guest_info(self.instance, self.context, None)
        self.assertEqual(instance.volume_used, 0.08)
        self.assertEqual(instance.volume_total, 0.95)
        self.assertIsNone(instance.volume_used_percent)
        self.assertIsNone(instance.mgr_extra_info, None)

    def test_load_guest_info_skipped_while_deleting(self):
        db_info = DBInstance(InstanceTasks.DELETING, name="TestInstance")
        db_info.id = '1'
        db_info.datastore_version_id = None
        db_info.server_status = 'ACTIVE'
        instance = DetailInstance(
            self.context, db_info,
            InstanceServiceStatus(ServiceStatuses.HEALTHY))
        instance.context = self.context
        self.assertEqual(InstanceStatus.SHUTDOWN, instance.status)

        instance = models.load_guest_info(instance, self.context, None)

        self.guest_client_mock.assert_not_called()
        self.assertIsNone(instance.volume_used)
        self.assertIsNone(instance.volume_total)
