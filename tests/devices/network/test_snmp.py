import asyncio
import json
import socket
from unittest.mock import AsyncMock, patch, sentinel

from django.test import SimpleTestCase
from pysnmp.proto import errind, rfc1905
from pysnmp.proto.rfc1902 import Integer32, ObjectIdentifier, OctetString

import net.devices.network.snmp as snmp_module

from net.devices.network.snmp import (
    ENT_SENSOR_PRECISION,
    ENT_SENSOR_SCALE,
    ENT_SENSOR_STATUS,
    ENT_SENSOR_TYPE,
    ENT_SENSOR_VALUE,
    HR_MEMORY_SIZE,
    HR_STORAGE_ALLOCATION_UNITS,
    HR_STORAGE_SIZE,
    HR_STORAGE_TYPE,
    HR_STORAGE_USED,
    HR_PROCESSOR_LOAD,
    IF_ADMIN_STATUS,
    IF_DESCR,
    IF_HC_IN,
    IF_HC_OUT,
    IF_HIGH_SPEED,
    IF_IN_DISCARDS,
    IF_IN_ERRORS,
    IF_MAC,
    IF_NAME,
    IF_OPER_STATUS,
    IF_OUT_DISCARDS,
    IF_OUT_ERRORS,
    QBRIDGE_VLAN_NAME,
    SYS_DESCR,
    SYS_NAME,
    SYS_UPTIME,
    VENDOR_OIDS,
    PySnmpSession,
    SnmpQueryError,
    collect_network_snmp,
    parse_snmp_snapshot,
)
from net.models import Network_Device

PHYSICAL_MEMORY = "1.3.6.1.2.1.25.2.1.2"


class MemorySession:
    def __init__(self, scalars=None, tables=None, error=None):
        self.scalars = scalars or {}
        self.tables = tables or {}
        self.error = error
        self.get_queries = []
        self.walk_queries = []

    async def get(self, oid):
        self.get_queries.append(oid)
        if self.error:
            raise self.error
        return self.scalars.get(oid)

    async def walk(self, oid):
        self.walk_queries.append(oid)
        if self.error:
            raise self.error
        return self.tables.get(oid, [])

    async def close(self):
        return None


class MemoryEngine:
    def __init__(self):
        self.closed = False

    def close_dispatcher(self):
        self.closed = True


class PrettyStatus:
    def __init__(self, text):
        self.text = text

    def __bool__(self):
        return True

    def prettyPrint(self):
        return self.text


class NetworkSnmpCollectionTests(SimpleTestCase):
    def setUp(self):
        self.device = Network_Device(
            ip="192.0.2.20",
            vendor="generic",
            connection_type="snmp",
            snmp_version="v2c",
            snmp_community="private-community",
            snmp_auth_password="auth-secret",
            snmp_priv_password="priv-secret",
        )

    def collect(self, session, selected_items):
        return collect_network_snmp(
            self.device,
            selected_items=selected_items,
            session_factory=lambda *_: session,
        )

    def memory_session(self, rows):
        """rows: (index, units, size, used[, storage_type])"""
        return MemorySession(tables={
            HR_STORAGE_TYPE: [(row[0], row[4] if len(row) > 4 else PHYSICAL_MEMORY)
                              for row in rows],
            HR_STORAGE_ALLOCATION_UNITS: [(row[0], row[1]) for row in rows],
            HR_STORAGE_SIZE: [(row[0], row[2]) for row in rows],
            HR_STORAGE_USED: [(row[0], row[3]) for row in rows],
        })

    def test_standard_mibs_produce_device_and_interface_details(self):
        session = MemorySession(
            scalars={
                SYS_NAME: "core-sw-1",
                SYS_DESCR: "Example Switch",
                "1.3.6.1.2.1.1.2.0": "1.3.6.1.4.1.9.1.1208",
                SYS_UPTIME: 12345,
            },
            tables={
                IF_NAME: [("1", "Gi0/1")],
                IF_DESCR: [("1", "uplink")],
                IF_MAC: [("1", bytes.fromhex("001122334455"))],
                IF_ADMIN_STATUS: [("1", 1)],
                IF_OPER_STATUS: [("1", 1)],
                IF_HIGH_SPEED: [("1", 1000)],
                IF_HC_IN: [("1", 1024)],
                IF_HC_OUT: [("1", 2048)],
                IF_IN_ERRORS: [("1", 2)],
                IF_OUT_ERRORS: [("1", 3)],
                IF_IN_DISCARDS: [("1", 4)],
                IF_OUT_DISCARDS: [("1", 5)],
            },
        )

        result = self.collect(session, ["device_info", "interface_status"])

        self.assertEqual(result.status, "success")
        self.assertEqual(result.data["device_info"]["system_name"], "core-sw-1")
        self.assertEqual(result.data["device_info"]["description"], "Example Switch")
        self.assertEqual(result.data["device_info"].get("object_id"),
                         "1.3.6.1.4.1.9.1.1208")
        self.assertEqual(result.data["device_info"]["uptime_ticks"], 12345)
        self.assertEqual(result.data["interface_status"]["interfaces"][0], {
            "index": "1",
            "name": "Gi0/1",
            "description": "uplink",
            "mac": "00:11:22:33:44:55",
            "admin_status": "up",
            "oper_status": "up",
            "speed_mbps": 1000,
            "in_octets": 1024,
            "out_octets": 2048,
            "in_errors": 2,
            "out_errors": 3,
            "in_discards": 4,
            "out_discards": 5,
        })
        self.assertIn(IF_HC_IN, result.raw["interface_status"])
        json.dumps(result.raw)

    def test_missing_oid_marks_only_that_item_missing(self):
        result = self.collect(MemorySession(scalars={SYS_NAME: "sw"}),
                              ["device_info", "temperature"])

        self.assertEqual(result.status, "partial")
        self.assertIn("device_info", result.data)
        self.assertNotIn("temperature", result.data)

    def test_host_resources_cpu_load_is_averaged(self):
        result = self.collect(
            MemorySession(tables={HR_PROCESSOR_LOAD: [("1", 10), ("2", 30)]}), ["cpu"])

        self.assertEqual(result.status, "success")
        self.assertEqual(result.data["cpu"], {"usage_percent": 20.0})

    def test_host_resources_memory_only_counts_valid_physical_rows(self):
        cases = (
            # single physical row
            ([("7", 1024, 2048, 512)],
             {"total_bytes": 2097152, "used_bytes": 524288, "usage_percent": 25.0}),
            # multiple physical rows aggregate; the non-memory row is ignored
            ([("7", 1024, 1000, 250), ("8", 2048, 500, 100),
              ("9", 1, 9999, 9999, "1.3.6.1.2.1.25.2.1.4")],
             {"total_bytes": 2048000, "used_bytes": 460800, "usage_percent": 22.5}),
        )
        for rows, expected in cases:
            with self.subTest(rows=rows):
                self.assertEqual(self.collect(self.memory_session(rows), ["memory"])
                                 .data["memory"], expected)

        invalid = self.collect(self.memory_session([("7", 1024, 100, 101)]), ["memory"])
        self.assertEqual(invalid.status, "failed")
        self.assertNotIn("memory", invalid.data)

    def test_entity_sensor_temperature_applies_scale_and_precision(self):
        result = self.collect(
            MemorySession(tables={
                ENT_SENSOR_TYPE: [("10", 8)],
                ENT_SENSOR_SCALE: [("10", 9)],
                ENT_SENSOR_PRECISION: [("10", 1)],
                ENT_SENSOR_VALUE: [("10", 425)],
                ENT_SENSOR_STATUS: [("10", 1)],
            }),
            ["temperature"],
        )

        self.assertEqual(result.data["temperature"], {"values_celsius": [42.5]})

    def test_invalid_entity_sensor_numbers_only_leave_temperature_missing(self):
        for scale, precision, raw_value in (
            (10**6, 0, 42),
            (9, 0, float("inf")),
            (9, float("nan"), 42),
            (9, 0, 10**100),
        ):
            with self.subTest(scale=scale, precision=precision, raw_value=raw_value):
                result = self.collect(
                    MemorySession(tables={
                        HR_PROCESSOR_LOAD: [("1", 25)],
                        ENT_SENSOR_TYPE: [("10", 8)],
                        ENT_SENSOR_SCALE: [("10", scale)],
                        ENT_SENSOR_PRECISION: [("10", precision)],
                        ENT_SENSOR_VALUE: [("10", raw_value)],
                        ENT_SENSOR_STATUS: [("10", 1)],
                    }),
                    ["cpu", "temperature"],
                )

                self.assertEqual(result.status, "partial")
                self.assertEqual(result.data["cpu"], {"usage_percent": 25.0})
                self.assertNotIn("temperature", result.data)

    def test_q_bridge_vlan_names_are_normalized_by_vlan_id(self):
        result = self.collect(
            MemorySession(tables={QBRIDGE_VLAN_NAME: [("10", "users"), ("20", "voice")]}),
            ["vlan_status"])

        self.assertEqual(result.data["vlan_status"], {"vlans": [
            {"vlan_id": 10, "name": "users"}, {"vlan_id": 20, "name": "voice"}]})

    def test_first_valid_vendor_candidate_wins_and_invalid_ones_do_not_block(self):
        first, second = VENDOR_OIDS["cisco"]["cpu"][:2]
        self.device.vendor = "Cisco Systems"
        session = MemorySession(scalars={first: 17, second: 99})
        self.assertEqual(self.collect(session, ["cpu"]).data["cpu"], {"usage_percent": 17.0})
        self.assertIn(first, session.get_queries)
        self.assertNotIn(second, session.get_queries)

        self.device.vendor = "cisco"
        session = MemorySession(scalars={first: 150, second: 23})
        self.assertEqual(self.collect(session, ["cpu"]).data["cpu"], {"usage_percent": 23.0})
        self.assertEqual(session.get_queries, [first, second])
        self.assertNotIn(HR_PROCESSOR_LOAD, session.walk_queries)

    def test_invalid_vendor_memory_values_fall_back_to_host_resources(self):
        total_oid = VENDOR_OIDS["cisco"]["memory_total"][0]
        used_oid = VENDOR_OIDS["cisco"]["memory_used"][0]
        self.device.vendor = "cisco"
        for scalars, rows, expected_percent, expected_oid in (
            ({total_oid: 0, used_oid: -1}, [("7", 1024, 1000, 250)], 25.0, HR_STORAGE_TYPE),
            ({total_oid: 100, used_oid: 200}, [("7", 1, 100, 20)], 20.0, HR_STORAGE_USED),
        ):
            with self.subTest(scalars=scalars):
                session = self.memory_session(rows)
                session.scalars = scalars
                result = self.collect(session, ["memory"])
                self.assertEqual(result.data["memory"]["usage_percent"], expected_percent)
                self.assertIn(expected_oid, session.walk_queries)

    def test_parser_uses_later_vendor_used_candidate_when_first_exceeds_total(self):
        total_oid = "1.3.6.1.4.1.9.99.1.0"
        invalid_used_oid = "1.3.6.1.4.1.9.99.2.0"
        valid_used_oid = "1.3.6.1.4.1.9.99.3.0"
        snapshot = {"scalars": {total_oid: 100, invalid_used_oid: 150,
                                valid_used_oid: 40}, "tables": {}}

        with patch.dict(VENDOR_OIDS["cisco"], {
            "memory_total": (total_oid,),
            "memory_used": (invalid_used_oid, valid_used_oid),
        }):
            data, _, completed = parse_snmp_snapshot(snapshot, ["memory"], "cisco")

        self.assertEqual(data["memory"],
                         {"total_bytes": 100, "used_bytes": 40, "usage_percent": 40.0})
        self.assertEqual(completed, {"memory"})

    def test_invalid_vendor_temperature_uses_entity_sensor_fallback(self):
        self.device.vendor = "cisco"
        result = self.collect(
            MemorySession(scalars={VENDOR_OIDS["cisco"]["temperature"][0]: "not-a-temperature"},
                          tables={
                              ENT_SENSOR_TYPE: [("10", 8)],
                              ENT_SENSOR_SCALE: [("10", 9)],
                              ENT_SENSOR_PRECISION: [("10", 0)],
                              ENT_SENSOR_VALUE: [("10", 41)],
                              ENT_SENSOR_STATUS: [("10", 1)],
                          }),
            ["temperature"])

        self.assertEqual(result.data["temperature"], {"values_celsius": [41]})

    def test_interface_without_identity_or_valid_status_is_incomplete(self):
        for tables in ({IF_HC_IN: [("9", 1234)], IF_OPER_STATUS: [("9", 99)]},
                       {IF_NAME: [("9", "   ")], IF_HC_IN: [("9", 1234)]}):
            with self.subTest(tables=tables):
                result = self.collect(MemorySession(tables=tables), ["interface_status"])
                self.assertEqual(result.status, "failed")
                self.assertNotIn("interface_status", result.data)

    def test_query_failures_have_fixed_categories_and_never_expose_secrets(self):
        expected = {
            "authentication": (True, "SNMP authentication failed"),
            "timeout": (False, "SNMP request timed out"),
            "unreachable": (False, "SNMP target unreachable"),
            "dependency": (True, "SNMP dependency unavailable"),
            "invalid_configuration": (True, "SNMP invalid configuration"),
            "response": (True, "SNMP response error"),
        }
        for category, (reachable, message) in expected.items():
            with self.subTest(category=category):
                result = self.collect(MemorySession(error=SnmpQueryError(category)),
                                      ["device_info"])
                serialized = json.dumps({"message": result.message, "data": result.data,
                                         "raw": result.raw})
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.reachable, reachable)
                self.assertEqual(result.message, message)
                for secret in ("private-community", "auth-secret", "priv-secret"):
                    self.assertNotIn(secret, serialized)

    def test_socket_and_dependency_exceptions_have_stable_categories(self):
        cases = (
            (socket.gaierror("private-community could not resolve"), "unreachable"),
            (OSError("no route for auth-secret"), "unreachable"),
            (ImportError("missing priv-secret dependency"), "dependency"),
            (RuntimeError("device rejected private-community"), "response"),
        )
        for error, category in cases:
            with self.subTest(error=type(error).__name__):
                raised = self._session_error(error)
                self.assertEqual(raised.category, category)
                for secret in ("private-community", "auth-secret", "priv-secret"):
                    self.assertNotIn(secret, str(raised))

    def _session_error(self, error):
        session = PySnmpSession(self.device, timeout=1)
        session.target = object()
        with patch("net.devices.network.snmp.get_cmd", new=AsyncMock(side_effect=error)), \
                self.assertRaises(SnmpQueryError) as raised:
            asyncio.run(session.get(SYS_NAME))
        asyncio.run(session.close())
        return raised.exception

    def test_unknown_snmp_configuration_fails_closed_without_secrets(self):
        base = {
            "snmp_version": "v3",
            "snmp_security_level": "authPriv",
            "snmp_auth_protocol": "sha256",
            "snmp_priv_protocol": "aes128",
        }
        for field, invalid_value in (
            ("snmp_version", "v1"),
            ("snmp_security_level", "private-community"),
            ("snmp_auth_protocol", "auth-secret"),
            ("snmp_priv_protocol", "priv-secret"),
        ):
            with self.subTest(field=field):
                for name, value in base.items():
                    setattr(self.device, name, value)
                self.device.snmp_username = "inspector"
                setattr(self.device, field, invalid_value)
                engine = MemoryEngine()
                with patch("net.devices.network.snmp.SnmpEngine", return_value=engine):
                    result = collect_network_snmp(
                        self.device, selected_items=["device_info"],
                        session_factory=PySnmpSession)

                serialized = json.dumps({"message": result.message, "data": result.data,
                                         "raw": result.raw})
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.message, "SNMP invalid configuration")
                self.assertTrue(engine.closed)
                self.assertNotIn(invalid_value, serialized)

    def test_empty_selection_performs_no_queries(self):
        """没有请求项就没有证据：不发查询，也不能记成功。"""
        session = MemorySession(scalars={SYS_NAME: "must-not-be-read"})

        result = self.collect(session, [])

        # 记 success 会让巡检台的成功台数虚高——没连上、没采到东西却算一次成功。
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.message, "未选择任何采集项。")
        self.assertEqual(result.data, {})
        self.assertEqual(session.get_queries, [])
        self.assertEqual(session.walk_queries, [])

    def test_pysnmp_adapter_preserves_normal_integer_values(self):
        session = PySnmpSession(self.device, timeout=1)
        session.target = object()
        response = (None, 0, 0, ((SYS_UPTIME, Integer32(7)),))

        with patch("net.devices.network.snmp.get_cmd", new=AsyncMock(return_value=response)):
            value = asyncio.run(session.get(SYS_UPTIME))
        asyncio.run(session.close())

        self.assertEqual(value, 7)

    def test_pysnmp_error_indications_and_statuses_are_classified(self):
        cases = (
            ((errind.requestTimedOut, 0, 0, ()), "timeout"),
            ((errind.authenticationFailure, 0, 0, ()), "authentication"),
            ((None, rfc1905.errorStatus.clone(5), 1, ()), "response"),
            ((None, 2, 1, ((ObjectIdentifier(SYS_NAME), OctetString("ignored")),)),
             "unsupported"),
            ((None, rfc1905.errorStatus.clone(2), 1,
              ((ObjectIdentifier(SYS_NAME), OctetString("ignored")),)), "unsupported"),
            ((None, "noSuchInstance", 1,
              ((ObjectIdentifier(SYS_NAME), OctetString("ignored")),)), "unsupported"),
            ((None, PrettyStatus("endOfMibView"), 1,
              ((ObjectIdentifier(SYS_NAME), OctetString("ignored")),)), "unsupported"),
            ((None, 0, 0, ((ObjectIdentifier(SYS_NAME), rfc1905.NoSuchObject()),)),
             "unsupported"),
            ((None, 0, 0, ((ObjectIdentifier(SYS_NAME), rfc1905.NoSuchInstance()),)),
             "unsupported"),
            ((None, 0, 0, ((ObjectIdentifier(SYS_NAME), rfc1905.EndOfMibView()),)),
             "unsupported"),
        )
        for response, category in cases:
            with self.subTest(category=category):
                session = PySnmpSession(self.device, timeout=1)
                session.target = object()
                with patch("net.devices.network.snmp.get_cmd",
                           new=AsyncMock(return_value=response)), \
                        self.assertRaises(SnmpQueryError) as raised:
                    asyncio.run(session.get(SYS_NAME))
                asyncio.run(session.close())
                self.assertEqual(raised.exception.category, category)

    def test_bulk_walk_stops_before_oid_outside_requested_subtree(self):
        session = PySnmpSession(self.device, timeout=1)
        session.target = object()
        response = (None, 0, 0, (
            (ObjectIdentifier(IF_NAME + ".1"), OctetString("Gi0/1")),
            (ObjectIdentifier(IF_DESCR + ".1"), OctetString("outside")),
        ))
        command = AsyncMock(return_value=response)

        with patch("net.devices.network.snmp.bulk_cmd", new=command):
            rows = asyncio.run(session.walk(IF_NAME))
        asyncio.run(session.close())

        self.assertEqual(rows, [("1", "Gi0/1")])
        self.assertEqual(command.await_count, 1)

    def test_v3_credentials_and_transport_target_use_device_settings(self):
        self.device.snmp_version = "v3"
        self.device.snmp_security_level = "authPriv"
        self.device.snmp_username = "inspector"
        self.device.snmp_auth_protocol = "sha256"
        self.device.snmp_auth_password = "auth-secret"
        self.device.snmp_priv_protocol = "aes128"
        self.device.snmp_priv_password = "priv-secret"
        self.device.snmp_context_name = "tenant-a"
        self.device.snmp_port = 1161
        self.device.snmp_retries = 3
        session = PySnmpSession(self.device, timeout=4)
        create_target = AsyncMock(return_value=sentinel.target)

        with patch.object(snmp_module.UdpTransportTarget, "create", new=create_target):
            target = asyncio.run(session._target())
        asyncio.run(session.close())

        self.assertIs(target, sentinel.target)
        self.assertEqual(session.credentials.userName, "inspector")
        self.assertEqual(session.credentials.authentication_key, "auth-secret")
        self.assertEqual(session.credentials.authentication_protocol,
                         snmp_module.usmHMAC192SHA256AuthProtocol)
        self.assertEqual(session.credentials.privacy_key, "priv-secret")
        self.assertEqual(session.credentials.privacy_protocol,
                         snmp_module.usmAesCfb128Protocol)
        self.assertEqual(str(session.context.contextName), "tenant-a")
        create_target.assert_awaited_once_with(("192.0.2.20", 1161), timeout=4, retries=3)

    def test_session_failures_close_the_dispatcher(self):
        for failing_dependency, version in (("ContextData", "v2c"), ("UsmUserData", "v3")):
            with self.subTest(failing_dependency=failing_dependency):
                self.device.snmp_version = version
                if version == "v3":
                    self.device.snmp_username = "inspector"
                engine = MemoryEngine()
                with patch("net.devices.network.snmp.SnmpEngine", return_value=engine), \
                        patch(f"net.devices.network.snmp.{failing_dependency}",
                              side_effect=RuntimeError("constructor failed")):
                    result = collect_network_snmp(
                        self.device, selected_items=["device_info"],
                        session_factory=PySnmpSession)

                self.assertEqual(result.status, "failed")
                self.assertEqual(result.message, "SNMP response error")
                self.assertTrue(engine.closed)

        engine = MemoryEngine()
        with patch("net.devices.network.snmp.SnmpEngine", return_value=engine):
            session = PySnmpSession(self.device, timeout=1)
        session.target = object()
        with patch("net.devices.network.snmp.get_cmd",
                   new=AsyncMock(return_value=(errind.requestTimedOut, 0, 0, ()))):
            result = self.collect(session, ["device_info"])

        self.assertEqual(result.message, "SNMP request timed out")
        self.assertTrue(engine.closed)

    def test_unsupported_oid_does_not_abort_other_oids_in_same_item(self):
        engine = MemoryEngine()
        with patch("net.devices.network.snmp.SnmpEngine", return_value=engine):
            session = PySnmpSession(self.device, timeout=1)
        session.target = object()
        responses = (
            (None, rfc1905.errorStatus.clone(2), 1, ()),
            (None, 0, 0, ((ObjectIdentifier(SYS_DESCR), OctetString("Example Switch")),)),
            (None, rfc1905.errorStatus.clone(2), 1, ()),
            (None, 0, 0, ((ObjectIdentifier(SYS_UPTIME), rfc1905.EndOfMibView()),)),
        )

        with patch("net.devices.network.snmp.get_cmd", new=AsyncMock(side_effect=responses)):
            result = self.collect(session, ["device_info"])

        self.assertEqual(result.status, "success")
        self.assertEqual(result.data["device_info"]["description"], "Example Switch")
        self.assertTrue(engine.closed)
