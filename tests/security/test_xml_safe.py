"""XML 炸弹防线：拒绝 DOCTYPE/ENTITY，且不能被前缀绕过。

前缀扫描只看前 N 字节是可以绕的：XML 允许根元素前出现任意长的注释，把
DOCTYPE 放到后面就能走过去。这里同时钉住「前缀再长也拦」和「干净 XML
照常解析」，避免把防线做成误伤。
"""
from io import BytesIO
from zipfile import ZipFile

from django.test import SimpleTestCase

from net.data_exchange.xlsx import read_xlsx_rows
from net.infrastructure.xml_safe import safe_fromstring


BILLION_LAUGHS = b'''<?xml version="1.0"?>
<!DOCTYPE lolz [
 <!ENTITY lol "lol">
 <!ENTITY lol1 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
 <!ENTITY lol2 "&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;">
]>
<lolz>&lol2;</lolz>'''

SHEET = (
    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>值</t></is></c></row></sheetData>'
    '</worksheet>'
)


def xlsx_with_sheet(sheet_xml):
    """read_xlsx_rows 只读 zip 里的工作表；只造这一项就够触发解析。"""
    output = BytesIO()
    with ZipFile(output, 'w') as archive:
        archive.writestr('xl/worksheets/sheet1.xml', sheet_xml)
    output.seek(0)
    return output


class SafeFromstringTests(SimpleTestCase):
    def test_plain_xml_still_parses(self):
        root = safe_fromstring(b'<root><item name="a">1</item></root>')
        self.assertEqual(root.find('item').get('name'), 'a')
        self.assertEqual(root.findtext('item'), '1')

    def test_doctype_is_rejected(self):
        with self.assertRaisesMessage(ValueError, 'DOCTYPE'):
            safe_fromstring(b'<?xml version="1.0"?><!DOCTYPE root><root/>')

    def test_entity_declaration_is_rejected(self):
        with self.assertRaises(ValueError):
            safe_fromstring(BILLION_LAUGHS)

    def test_a_long_prefix_cannot_hide_the_doctype(self):
        """当前缀超过旧实现扫描的 4096 字节时，DOCTYPE 仍然必须被拦下。"""
        padding = b'<!--' + b'x' * 8192 + b'-->'
        payload = padding + b'<!DOCTYPE root [<!ENTITY e "boom">]><root>&e;</root>'
        self.assertGreater(len(payload), 4096)
        with self.assertRaises(ValueError):
            safe_fromstring(payload)

    def test_declaration_matching_ignores_case(self):
        with self.assertRaises(ValueError):
            safe_fromstring(b'<!dOcTyPe root><root/>')

    def test_text_payloads_are_checked_too(self):
        with self.assertRaises(ValueError):
            safe_fromstring('<!DOCTYPE root><root/>')


class XlsxImportTests(SimpleTestCase):
    def test_clean_sheet_is_read(self):
        rows = read_xlsx_rows(
            xlsx_with_sheet(SHEET), max_rows=10, max_columns=10, max_cell_chars=100,
        )
        self.assertEqual(rows, [['值']])

    def test_entity_bomb_in_a_sheet_is_rejected(self):
        """真正的入口：恶意 xlsx 必须在这一步失败，而不是把解析器拖死。"""
        sheet = BILLION_LAUGHS.replace(
            b'<lolz>&lol2;</lolz>',
            b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            b'</worksheet>',
        )
        with self.assertRaisesMessage(ValueError, 'DOCTYPE'):
            read_xlsx_rows(
                xlsx_with_sheet(sheet), max_rows=10, max_columns=10, max_cell_chars=100,
            )
