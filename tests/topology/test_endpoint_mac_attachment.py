from datetime import UTC, datetime, timedelta

from django.test import SimpleTestCase

from topology.presentation import _ancestor_map, _mac_parent, _mac_set


class MacSetTests(SimpleTestCase):
    """终端 MAC 字段是自由文本，拆分与归一化必须和 observations 同一套。"""

    def test_space_separated_macs_are_split(self):
        # 原来正则写成 r'[,s;]+'，s 是普通字符而不是 \s，
        # 空格分隔的多 MAC 会整串粘成一个，这个终端永远命中不了 MAC 表。
        self.assertEqual(
            _mac_set('aa:bb:cc:dd:ee:01 aa:bb:cc:dd:ee:02'),
            {'aabbccddee01', 'aabbccddee02'},
        )

    def test_mixed_separators_and_case(self):
        self.assertEqual(
            _mac_set('AA-BB-CC-DD-EE-01, aa:bb:cc:dd:ee:02; aabbccddee03'),
            {'aabbccddee01', 'aabbccddee02', 'aabbccddee03'},
        )

    def test_empty_and_blank_fields(self):
        self.assertEqual(_mac_set(''), set())
        self.assertEqual(_mac_set(None), set())
        self.assertEqual(_mac_set(' , ; '), set())


def _device(node_id, site, *, kind='backbone', tier=3, site_id=0):
    return {
        'id': node_id, 'kind': kind, 'site': site, 'site_id': site_id, 'tier': tier,
        'label': node_id.upper(), 'child_count': 0,
    }


class MacParentTests(SimpleTestCase):
    """一块网卡（一个 MAC）只接一台设备；级联穿透的证据不能画成边。"""

    def setUp(self):
        self.now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)

    def parents(self, endpoint, network_by_id, mac_locations, ancestors=None):
        return [
            item['parent']['id']
            for item in _mac_parent(endpoint, network_by_id, mac_locations, ancestors)
        ]

    def test_prefers_same_site(self):
        network = {
            'networks:near': _device('networks:near', '总部'),
            'networks:far': _device('networks:far', '分部'),
        }
        endpoint = {'site': '总部', '_macs': {'aabbccddee01', 'aabbccddee02'}}
        mac_locations = {
            'aabbccddee01': [('far', 'GE0/0/1', self.now)],
            'aabbccddee02': [('near', 'GE0/0/2', self.now - timedelta(hours=1))],
        }

        self.assertEqual(
            self.parents(endpoint, network, mac_locations),
            ['networks:near', 'networks:far'],
        )

    def test_prefers_latest_learning_when_site_matches(self):
        network = {
            'networks:old': _device('networks:old', '总部'),
            'networks:new': _device('networks:new', '总部'),
        }
        endpoint = {'site': '总部', '_macs': {'aabbccddee01', 'aabbccddee02'}}
        mac_locations = {
            'aabbccddee01': [('old', 'GE0/0/1', self.now - timedelta(hours=5))],
            'aabbccddee02': [('new', 'GE0/0/2', self.now)],
        }

        self.assertEqual(
            self.parents(endpoint, network, mac_locations),
            ['networks:new', 'networks:old'],
        )

    def test_leaf_wins_over_upstream_for_the_same_mac(self):
        # 级联时核心从下联口也学得到同一个 MAC；一块网卡只有一根线，只留接入交换机。
        core = _device('networks:core', '总部', tier=1)
        access = _device('networks:access', '总部')
        network = {'networks:core': core, 'networks:access': access}
        ancestors = _ancestor_map([core, access], [{
            'local_device_id': 'core', 'remote_device_id': 'access',
            'resolution_status': 'resolved',
        }])
        endpoint = {'site': '总部', '_macs': {'aabbccddee01'}}
        mac_locations = {'aabbccddee01': [
            # 上游学到的时刻反而更新：时间不能推翻叶子判定。
            ('core', 'GE0/0/24', self.now),
            ('access', 'GE0/0/2', self.now - timedelta(hours=5)),
        ]}

        parents = _mac_parent(endpoint, network, mac_locations, ancestors)

        self.assertEqual([item['parent']['id'] for item in parents], ['networks:access'])
        self.assertEqual(parents[0]['evidence']['interface'], 'GE0/0/2')

    def test_access_point_wins_over_its_uplink_switch(self):
        # 无线客户端的 MAC 会在 AP 和 AP 的上联交换机同时出现，边要指向 AP。
        # 上联交换机是 AP 的祖先（由物理链路算出），所以它只是级联穿透的证据。
        ap = _device('networks:ap', '总部', kind='endpoint', tier=None, site_id=None)
        access = _device('networks:access', '总部')
        endpoint = {'site': '总部', '_macs': {'aabbccddee01'}}
        mac_locations = {'aabbccddee01': [
            ('access', 'GE0/0/2', self.now),
            ('ap', 'WLAN1', self.now - timedelta(hours=1)),
        ]}
        ancestors = {'networks:ap': {'networks:access'}, 'networks:access': set()}

        parents = _mac_parent(
            endpoint, {'networks:ap': ap, 'networks:access': access},
            mac_locations, ancestors)

        self.assertEqual([item['parent']['id'] for item in parents], ['networks:ap'])
        self.assertEqual(parents[0]['evidence']['interface'], 'WLAN1')

    def test_tier_is_only_a_fallback_when_links_are_unknown(self):
        # 没有任何链路数据时，才算不出上下游，退回按 tier 粗排：接入比核心靠叶子。
        core = _device('networks:core', '总部', tier=1)
        access = _device('networks:access', '总部', tier=3)
        endpoint = {'site': '总部', '_macs': {'aabbccddee01'}}
        mac_locations = {'aabbccddee01': [
            ('core', 'GE0/0/24', self.now),
            ('access', 'GE0/0/2', self.now - timedelta(hours=5)),
        ]}

        parents = _mac_parent(
            endpoint, {'networks:core': core, 'networks:access': access},
            mac_locations)

        self.assertEqual([item['parent']['id'] for item in parents], ['networks:access'])

    def test_no_hit_returns_empty_list(self):
        network = {'networks:a': _device('networks:a', '总部')}
        endpoint = {'site': '总部', '_macs': {'ffffffffffff'}}

        self.assertEqual(
            _mac_parent(
                endpoint, network,
                {'aabbccddee01': [('a', 'GE0/0/1', self.now)]},
            ),
            [],
        )

    def test_single_location_tuple_is_still_accepted(self):
        # mac_locations 老返回值是单条二元组，升级期间两种形状都要能读。
        network = {'networks:a': _device('networks:a', '总部')}
        endpoint = {'site': '总部', '_macs': {'aabbccddee01'}}

        parents = _mac_parent(
            endpoint, network, {'aabbccddee01': ('a', 'GE0/0/1')})

        self.assertEqual([item['parent']['id'] for item in parents], ['networks:a'])
        self.assertNotIn('observed_at', parents[0]['evidence'])

    def test_evidence_is_human_readable(self):
        # _macs 里的 MAC 已由 _mac_set 归一化；证据要还原成冒号写法给人看。
        network = {'networks:a': _device('networks:a', '总部')}
        endpoint = {'site': '总部', '_macs': {'aabbccddee01'}}

        parents = _mac_parent(
            endpoint, network,
            {'aabbccddee01': [('a', 'GE0/0/1', self.now)]},
        )

        self.assertEqual(parents[0]['evidence'], {
            'kind': 'mac', 'mac': 'aa:bb:cc:dd:ee:01',
            'interface': 'GE0/0/1', 'observed_at': '2026-11-28T12:00:00Z',
        })
