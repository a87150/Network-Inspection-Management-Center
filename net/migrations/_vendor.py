"""手写 DDL 迁移的后端分派。

老库里 net_alertchannel / net_alertpolicy 等表的主键是 MariaDB 原生 uuid，
Django 的 CreateModel / AddField 会按 char(32) 建列，外键两侧类型不一致直接
errno 150，所以 0077 / 0078 / 0090 / 0091 的对象都手写 DDL，state 另外描述。

PostgreSQL / SQLite 没有这个历史包袱，Django 自己生成的 DDL 才是对的。
IfNotMySQL 把一组普通迁移操作只在非 MySQL 后端执行，数据库侧不必再为每个
后端手写一遍；state 仍由各迁移的 state_operations 描述，makemigrations 看到的
只有一份事实。
"""
from django.db.migrations.operations.base import Operation


class IfNotMySQL(Operation):
    """只在非 MySQL 后端执行一组数据库操作；MySQL 上什么都不做。"""

    serialization_expand_args = ["operations"]

    def __init__(self, operations):
        self.operations = list(operations)

    def deconstruct(self):
        return (self.__class__.__name__, [self.operations], {})

    def state_forwards(self, app_label, state):
        for operation in self.operations:
            operation.state_forwards(app_label, state)

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "mysql":
            return
        for operation in self.operations:
            next_state = from_state.clone()
            operation.state_forwards(app_label, next_state)
            operation.database_forwards(
                app_label, schema_editor, from_state, next_state)
            from_state = next_state

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "mysql":
            return
        # from_state 是整组操作执行后的状态，to_state 是执行前的状态。
        # 按正向顺序重放 state，才能拿到每个操作自己的 from/to。
        state = to_state
        states = [state]
        for operation in self.operations:
            state = state.clone()
            operation.state_forwards(app_label, state)
            states.append(state)
        for index in range(len(self.operations) - 1, -1, -1):
            self.operations[index].database_backwards(
                app_label, schema_editor, states[index + 1], states[index])

    def describe(self):
        return "IfNotMySQL(%s)" % ", ".join(
            operation.describe() for operation in self.operations)

