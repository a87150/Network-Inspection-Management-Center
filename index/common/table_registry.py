"""Compatibility re-export of the table definitions now owned by the net kernel.

The definitions moved to :mod:`net.infrastructure.table_definitions` so the
kernel no longer imports the `index` shell.  This module keeps the historical
`index.common.table_registry` import path working for existing callers.
"""

from net.infrastructure.table_definitions import (
    TABLE_DEFINITIONS,
    TableDefinition,
    TableField,
    get_table_definition,
    project_record_definition,
)

__all__ = [
    'TABLE_DEFINITIONS',
    'TableDefinition',
    'TableField',
    'get_table_definition',
    'project_record_definition',
]
