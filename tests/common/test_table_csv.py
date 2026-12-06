import csv
from io import StringIO

from django.test import RequestFactory, TestCase

from index.common.exports import table_export
from net.data_exchange.table_csv import export_csv
from net.models import People
from tests import response_body


def read_rows(response):
    return list(csv.reader(StringIO(response_body(response).decode('utf-8-sig'))))


class TableCsvExportTests(TestCase):
    def test_export_csv_writes_header_and_every_input_row(self):
        rows = read_rows(export_csv([
            ('姓名', '手机号'),
            ('Alice', '+86 00123'),
            ('Bob', '999'),
        ], 'people.csv'))
        self.assertEqual(rows, [
            ['姓名', '手机号'],
            ['Alice', "'+86 00123"],
            ['Bob', '999'],
        ])

    def test_export_csv_keeps_queryset_filtering_applied_by_the_caller(self):
        People.objects.create(employee_id='P1', name='Alice', phone='+86 00123')
        People.objects.create(employee_id='P2', name='Bob', phone='999')
        request = RequestFactory().get('/', {'filter_phone': '00123'})
        rows = read_rows(table_export(request, 'people'))
        phone_column = rows[0].index('手机号')
        self.assertEqual(len(rows), 2)
        self.assertEqual([row[phone_column] for row in rows[1:]], ["'+86 00123"])
