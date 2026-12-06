import csv
from collections.abc import Mapping
from urllib.parse import quote

from django.http import StreamingHttpResponse


FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r', '\n')


def _raw_value(record, source):
    if isinstance(record, Mapping):
        return record.get(source)
    value = record
    for part in source.split('__'):
        value = value.get(part) if isinstance(value, Mapping) else getattr(value, part, None)
        if value is None:
            break
    return value


def _spreadsheet_safe(value):
    if not isinstance(value, str) or not value:
        return value
    candidate = value.lstrip()
    if value.startswith(FORMULA_PREFIXES) or candidate.startswith(FORMULA_PREFIXES):
        return f"'{value}"
    return value


class _CsvBuffer:
    def write(self, value):
        return value


def export_csv(rows, filename):
    """Stream an iterable of CSV rows as a UTF-8 download.

    The first row is the header.  Column selection and value rendering stay
    with the caller because both depend on the table definition, which is an
    index concern; this function only serializes rows.
    """
    def stream():
        yield '\ufeff'
        writer = csv.writer(_CsvBuffer(), lineterminator='\r\n')
        for row in rows:
            yield writer.writerow([_spreadsheet_safe(value) for value in row])

    response = StreamingHttpResponse(stream(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return response
