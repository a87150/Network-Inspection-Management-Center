"""Target rule field mapping shared by inspection forms and schedules."""

from net.models import (
    InspectionProfile,
    Network_Device,
    Server,
    WeakCurrentDevice,
)


_ASSET_MODELS = {
    InspectionProfile.DeviceType.NETWORK_DEVICE: Network_Device,
    InspectionProfile.DeviceType.SERVER: Server,
    InspectionProfile.DeviceType.WEAK_CURRENT: WeakCurrentDevice,
}


def target_rule_fields(device_type):
    """Only public registry fields that map directly to non-secret model fields."""
    from net.infrastructure.table_definitions import get_table_definition
    key = {'server': 'servers', 'network_device': 'networks', 'monitor': 'weakcurrent'}[device_type]
    model = _ASSET_MODELS[device_type]
    concrete = {field.name: field for field in model._meta.concrete_fields}
    return {field.source: (concrete[field.source], field.label)
            for field in get_table_definition(key).fields
            if field.filterable and field.source in concrete}
