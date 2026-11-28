from django.test import SimpleTestCase
from net.devices.pc.matching import match_person


class NameDescriptionTests(SimpleTestCase):
    def test_all_name_sources_and_both_sides_ignore_description(self):
        roster = [{'id': '1', 'employee_id': 'H-001', 'name': '测试乙-人员备注'}]
        for field in ('当前登录用户姓名', '当前登录用户名', '姓名'):
            with self.subTest(field=field):
                self.assertEqual(match_person({field: ' 测试乙 -示例客服部门-备注 '}, roster), (roster[0], 'matched'))
        self.assertEqual(roster[0]['name'], '测试乙-人员备注')
        self.assertEqual(match_person({'当前登录用户工号': 'H-001'}, roster), (roster[0], 'matched'))
        self.assertEqual(match_person({'当前登录用户工号': 'OTHER', '姓名': '测试乙-备注'}, roster), (None, 'unmatched'))
        self.assertEqual(match_person({'姓名': '-备注'}, roster), (None, 'missing'))
        self.assertEqual(match_person({'姓名': '测试乙-备注'}, roster + [{'id': '2', 'employee_id': 'H-002', 'name': '测试乙'}]), (None, 'ambiguous'))

    def test_placeholders_are_not_identifiers(self):
        """「未采集」表示没采到，不能当标识符去查名册。

        旧行为：normalize_login('未采集') 返回 '未采集'，于是工号未知的机器被判成
        unmatched（有证据但不匹配），而不是 missing（没有证据）。两者在界面上
        是不同结论，前者会把「没采到」报成「采到了但对不上人」。
        """
        roster = [{'id': '1', 'employee_id': 'E001', 'name': '张三'}]
        # 工号是占位符，计算机名才是有效工号：应当继续按计算机名匹配。
        self.assertEqual(
            match_person({'当前登录用户工号': '未采集', '计算机名': 'E001'}, roster),
            (roster[0], 'matched'),
        )
        # 全是占位符：没有证据。
        self.assertEqual(
            match_person(
                {'当前登录用户工号': '未采集', '当前登录用户姓名': '未采集', '计算机名': '未采集'},
                roster,
            ),
            (None, 'missing'),
        )
        # 大小写与空白同样当作占位符。
        self.assertEqual(match_person({'当前登录用户工号': ' UNKNOWN '}, roster), (None, 'missing'))
        # 正常工号不受影响。
        self.assertEqual(match_person({'当前登录用户工号': 'E001'}, roster), (roster[0], 'matched'))
