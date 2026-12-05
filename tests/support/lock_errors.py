"""构造一个当前后端会认成「瞬时锁冲突」的 OperationalError。

锁重试路径原先只有 SQLite 用例，而生产跑的是 MariaDB：MySQL 的 1205/1213
和 PostgreSQL 的 40001/40P01 同样是一过性冲突，却从来没被验证过会重试。
这几个用例统一从这里取错误，跑到哪个后端就注入哪个后端的错误码。
"""
from django.db import OperationalError, connection


def transient_lock_error():
    vendor = connection.vendor
    if vendor == 'sqlite':
        return OperationalError('database is locked')
    if vendor == 'mysql':
        return OperationalError(1205, 'Lock wait timeout exceeded; try restarting transaction')
    if vendor == 'postgresql':
        error = OperationalError('40001')
        error.pgcode = '40001'
        return error
    raise AssertionError('未覆盖的数据库后端：%s' % vendor)


def non_lock_error():
    """同一个后端下不会被当成锁冲突的 OperationalError。"""
    vendor = connection.vendor
    if vendor == 'sqlite':
        return OperationalError('no such table: definitely_missing')
    if vendor == 'mysql':
        return OperationalError(1146, "Table 'x.definitely_missing' doesn't exist")
    if vendor == 'postgresql':
        error = OperationalError('42P01')
        error.pgcode = '42P01'
        return error
    raise AssertionError('未覆盖的数据库后端：%s' % vendor)
