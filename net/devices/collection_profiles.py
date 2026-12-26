"""Resolve immutable non-secret device settings before enqueueing."""
from copy import deepcopy
import hashlib
import json
import math
import re
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ValidationError

VENDORS = {
    'networks': [('', '全部厂商'), ('huawei', '华为'), ('h3c', '华三'),
                 ('ruijie', '锐捷'), ('sangfor', '深信服'), ('cisco', '思科'), ('generic', '其他')],
    'weakcurrent': [('', '全部厂商'), ('hikvision', '海康威视'), ('dahua', '大华'),
                 ('uniview', '宇视'), ('tiandy', '天地伟业'), ('zkteco', '中控智慧'), ('generic', '其他')],
    'servers': [],
}


def vendor_choices(kind, current=''):
    """Offer category-specific brands, retaining only this record's legacy value.

    current 是这条记录已经存着的值，可能是别名或错拼。先归一化：能对上已知
    选项就当它不存在（用户看到的还是那个品牌），对不上才追加，并且标出来。
    """
    choices = list(VENDORS[kind])
    if kind != 'servers' and current:
        resolved = normalize_vendor(current)
        known = dict(choices)
        if resolved not in known:
            choices.append((resolved, str(current) + '（已有值）'))
    return choices

SUBTYPES = {
 'networks': [('','全部类型'),('router','路由器'),('switch','交换机'),('ac','无线控制器 AC'),('ac_gateway','上网行为管理 / 安全网关 AC'),('ap','无线 AP'),('firewall','防火墙'),('other','其他')],
 'weakcurrent': [('','全部类型'),('nvr','录像机'),('camera','监控摄像头'),('access','门禁'),('intercom','对讲'),('broadcast','广播'),('printer','打印机'),('environment','温湿度计'),('other','其他')],
 'servers': [('','全部类型'),('linux','Linux'),('windows','Windows')],
}
def device_type_label(kind, value):
    """台账里存的是代码（switch/camera）或历史自由文本，这里统一翻成中文。

    认不出来的原样返回 —— 台账允许自由文本，不能因为没有标签就显示空白。
    新增设备类型只需要改 SUBTYPES 一处，表格、筛选、设备选择器都会跟着变。

    空值直接放行：SUBTYPES 的第一项是表单专用的「全部类型」，不是设备类型。
    """
    if not value:
        return value
    return dict(SUBTYPES.get(kind, ())).get(str(value), value)


# 别名表是录入容错的第一道口子：CSV 导入、手工填写、旧系统迁移都会带进
# 品牌的中文名、缩写和错拼。这里认出来的值会被归一成代码，认不出来的原样
# 保留（台账允许自由文本），但那就成了表单里那个「多出来的选项」。
# 'h3' 是 h3c 被截断的常见写法，不归一化就会在「其他」后面挂出一条裸值。
ALIASES = {'华为':'huawei','huawei':'huawei','华三':'h3c','h3':'h3c','h3c':'h3c','锐捷':'ruijie','ruijie':'ruijie','深信服':'sangfor','sangfor':'sangfor','思科':'cisco','cisco':'cisco','海康':'hikvision','海康威视':'hikvision','大华':'dahua','其它':'generic','其他':'generic','宇视':'uniview','天地伟业':'tiandy','中控':'zkteco','中控智慧':'zkteco'}
TYPE_ALIASES = {'路由':'router','路由器':'router','交换':'switch','交换机':'switch','核心交换机':'switch','接入交换机':'switch','汇聚交换机':'switch','access switch':'switch','core switch':'switch','distribution switch':'switch','接入':'switch','核心':'switch','汇聚':'switch','poe交换机':'switch','边界网关':'router','边界路由器':'router','无线接入点':'ap','无线控制器':'ac','上网行为管理':'ac_gateway','安全网关':'ac_gateway','无线ap':'ap','防火墙':'firewall','录像机':'nvr','硬盘录像机':'nvr','dvr':'nvr','监控':'camera','摄像头':'camera','摄像机':'camera','门禁':'access','门禁控制器':'access','对讲':'intercom','广播':'broadcast','打印机':'printer','温湿度计':'environment','温湿度传感器':'environment','闸机':'access','门禁闸机':'access'}
SECRET_FIELDS = ('snmp_community','snmp_auth_password','snmp_priv_password')
SNMP_FIELDS = ('snmp_version','snmp_port','snmp_security_level','snmp_username','snmp_auth_protocol','snmp_priv_protocol','snmp_context_name','snmp_retries')
NETWORK_KEYS = {'version','vendor','subtype','commands','parsers','snmp_oids','mib_modules','snmp_transforms'}


def normalize_vendor(value):
    value = str(value or '').strip().casefold()
    return ALIASES.get(value, value)


def normalize_subtype(kind, value):
    value = str(value or '').strip().casefold()
    return TYPE_ALIASES.get(value, value)


ENUM_FIELDS = {'vendor': VENDORS, 'device_type': SUBTYPES}


def resolve_enum(kind, field, value):
    """把台账的枚举字段解析成已知代码；认不出返回 None。

    与 normalize_vendor / normalize_subtype 的分工：那两个只做别名替换，认不出
    也把原值还回去（台账曾经允许自由文本，界面上靠「（已有值）」兜着）；这里
    回答的是另一个问题——这个值到底该不该入库。认不出就是 None，由模型层报错。

    三态：'' 表示没填（放行），代码表示认得（可能由别名归一而来），
    None 表示填了但不认识（拒绝）。
    """
    text = str(value or '').strip()
    if not text:
        return ''
    source = ENUM_FIELDS[field].get(kind, ())
    codes = {code for code, _label in source if code}
    canonical = normalize_vendor(text) if field == 'vendor' else normalize_subtype(kind, text)
    return canonical if canonical in codes else None


def enum_error(kind, field, value):
    """认不出时给用户的提示：说清该字段能填什么。"""
    source = ENUM_FIELDS[field].get(kind, ())
    labels = [label for code, label in source if code]
    name = '厂商' if field == 'vendor' else '设备类型'
    return '%s「%s」不是已知取值，可选：%s。' % (name, value, '、'.join(labels))


def normalize_version_match(value):
    return ' '.join(str(value or '').split()).casefold()


def _version_template(leaf, templates, version):
    text = normalize_version_match(version)
    candidates = []
    if leaf and leaf.subtype and text:
        for row in templates:
            keyword = normalize_version_match(row.version_match)
            if (not row.is_enabled or not keyword or row.parent_id != leaf.pk
                    or row.vendor != leaf.vendor or row.subtype != leaf.subtype):
                continue
            # A version 7.1 rule must not also match 17.1 or 7.10.
            pattern = (r'(?<!\d)' if keyword[0].isdigit() else '') + re.escape(keyword)
            pattern += r'(?!\d)' if keyword[-1].isdigit() else ''
            if re.search(pattern, text):
                candidates.append(row)
    if candidates:
        longest = max(len(row.version_match) for row in candidates)
        winners = [row for row in candidates if len(row.version_match) == longest]
        if len(winners) == 1:
            return winners[0], {'status': 'matched', 'keyword': winners[0].version_match, 'version': version}
        return leaf, {'status': 'ambiguous', 'version': version, 'message': '多个同等精确的系统版本模板匹配，已使用设备类型模板；请细化关键字或为设备指定模板。'}
    return leaf, {'status': 'unmatched' if text else 'unknown', 'version': version}


def merge(base, override):
    result = deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def collection_method_choices(kind, item):
    if item == 'inspection_collection':return []
    if kind == 'networks':
        from net.inspections.selection import NETWORK_FUNCTION_ITEMS
        if item == 'lldp_neighbors':return [('snmp','SNMP'),('ssh','SSH 命令'),('auto','SNMP + SSH 自动补充')]
        if item in NETWORK_FUNCTION_ITEMS:return [('ssh','SSH 命令')]
        if item == 'traffic':return [('snmp','SNMP')]
        if item in {'logs','config_info'}:return [('ssh','SSH 命令')]
        return [('snmp','SNMP'),('ssh','SSH 命令'),('auto','按设备默认方式')]
    if kind == 'servers':return [('auto','按服务器连接方式：Linux SSH / Windows Agent 或 SSH')]
    choices=[('auto','继承设备协议'),('api','HTTP API')]
    if item in {'device_info','status_data'}:choices.append(('snmp','SNMP'))
    if item == 'status_data':choices.append(('ping','Ping 在线检查'))
    return choices


def item_transports(kind, asset, effective):
    """这台设备每个巡检项目实际会走的采集方式，形如 {'cpu': 'SNMP/SSH'}。

    口径跟着采集器走：网络用 _network_item_plan，服务器按连接方式，
    弱电按 _collect_auto 的 SNMP -> HTTP API -> Ping 首选。
    所以界面上写的备注就是真会用的那条路，而不是「理论上可以怎么采」。
    """
    items = supported_collection_items(kind, asset, effective)
    if kind == 'servers':
        windows = str(getattr(asset, 'server_type', '')).lower() == 'windows'
        label = 'SSH' if not windows or str(getattr(asset, 'connection_type', '')).lower() == 'ssh' else 'HTTP'
        return {item: label for item in items}
    if kind == 'networks':
        connection = getattr(asset, 'connection_type', '')
        if connection == 'sangfor_api':
            return {item: 'HTTP API' for item in items}
        from net.devices.network.collector import _network_item_plan
        snmp_items, ssh_items, _ = _network_item_plan(connection, items, effective.get('item_methods'))
        return {item: '/'.join(label for label, group in (('SNMP', snmp_items), ('SSH', ssh_items))
                               if item in group) for item in items}
    has_snmp = bool(effective.get('snmp'))
    label = 'SNMP' if has_snmp else ('HTTP API' if getattr(asset, 'api_url', '') else 'Ping 在线检查')
    return {item: label for item in items}


def validate_settings(kind, value):
    from net.inspections.issues import PROJECT_RULES, METRIC_DEFAULTS
    if kind not in SUBTYPES or not isinstance(value, dict):
        raise ValidationError('设备配置必须是当前类别的 JSON 对象。')
    allowed = NETWORK_KEYS | {'selected_items','alert_items','severity_overrides','thresholds','protocol','snmp','item_methods','item_enabled'}
    if set(value) - allowed:
        raise ValidationError('配置包含不支持的字段。')
    if len(json.dumps(value, ensure_ascii=False)) > 262144:
        raise ValidationError('配置内容超过 256 KB。')
    rules = PROJECT_RULES[kind]
    states=value.get('item_enabled',{})
    if not isinstance(states,dict) or any(item not in rules or not isinstance(enabled,bool) for item,enabled in states.items()):
        raise ValidationError('项目适用状态无效。')
    methods=value.get('item_methods',{})
    if not isinstance(methods,dict) or any(item not in rules or method not in dict(collection_method_choices(kind,item)) for item,method in methods.items()):
        raise ValidationError('巡检项目的采集方式不适用于当前设备类别。')

    for field in ('selected_items','alert_items'):
        items = value.get(field)
        if items is not None and (not isinstance(items,list) or any(not isinstance(x,str) or x not in rules for x in items) or len(items)!=len(set(items))):
            raise ValidationError('巡检或告警项目不属于当前设备类别。')
    if 'inspection_collection' in value.get('selected_items',[]):
        raise ValidationError('采集连接属于告警项目，请勿作为采集字段。')
    for field in ('severity_overrides','thresholds'):
        if field in value and not isinstance(value[field],dict):
            raise ValidationError('规则和阈值必须是 JSON 对象。')
    for key, level in value.get('severity_overrides',{}).items():
        if key.removeprefix('missing.') not in rules or level not in {'info','warning','critical'}:
            raise ValidationError('问题等级配置无效。')
    for key, threshold in value.get('thresholds',{}).items():
        if key not in METRIC_DEFAULTS.get(kind,{}) or isinstance(threshold,bool) or not isinstance(threshold,(int,float)) or not math.isfinite(threshold) or not 0 < threshold <= (200 if key=='temperature' else 100):
            raise ValidationError('指标阈值不属于当前设备类别或超出范围。')
    snmp = value.get('snmp',{})
    if not isinstance(snmp,dict) or set(snmp)-set(SNMP_FIELDS):
        raise ValidationError('SNMP 凭据必须在独立密码字段填写，不能放入模板。')
    from net.models.devices import Network_Device
    for key, item in snmp.items():
        Network_Device._meta.get_field(key).clean(item, None)
    if value.get('protocol','auto') not in {'auto','api','snmp','ping'}:
        raise ValidationError('安防采集协议无效。')
    if kind != 'weakcurrent' and ('protocol' in value or 'snmp' in value):
        raise ValidationError('网络设备 SNMP 连接参数请在设备基本配置中填写。')
    if any(key in value for key in ('commands','parsers','snmp_oids','mib_modules','snmp_transforms')):
        from net.devices.network.templates import validate_collection_settings
        validate_collection_settings({k:v for k,v in value.items() if k in NETWORK_KEYS})
        if value.get('snmp_oids'):
            from net.devices.network import snmp as snmp_module
            supported = {'cpu', 'memory_total', 'memory_used', 'temperature'} | {
                name.lower() for name, oid in vars(snmp_module).items()
                if name.isupper() and isinstance(oid, str) and oid.startswith('1.3.6.')
            }
            if set(value['snmp_oids']) - supported:
                raise ValidationError('Unsupported SNMP metric key; use a standard MIB field or cpu, memory_total, memory_used, temperature.')

    if kind != 'networks' and (value.get('commands') or value.get('parsers')):
        raise ValidationError('自定义 SSH 命令与解析仅用于网络设备。')
    for key in ('severity_overrides','thresholds'):
        if key in value and not isinstance(value[key],dict):
            raise ValidationError('规则和阈值必须是 JSON 对象。')
    return value


def _cipher():
    try:
        return Fernet(settings.DEVICE_BACKUP_ENCRYPTION_KEY)
    except Exception:
        raise ValidationError('保存 SNMP 凭据需配置 DEVICE_BACKUP_ENCRYPTION_KEY。') from None


def encrypt_credentials(values):
    return _cipher().encrypt(json.dumps(values).encode()).decode() if values else ''


def decrypt_credentials(binding):
    if not binding or not binding.encrypted_credentials:
        return {}
    try:
        return json.loads(_cipher().decrypt(binding.encrypted_credentials.encode()))
    except (InvalidToken, ValueError, TypeError):
        raise ValidationError('设备 SNMP 凭据无法解密，请检查加密密钥。') from None


def supported_collection_items(kind, asset, effective):
    from net.inspections.selection import NETWORK_FIELDS, NETWORK_FUNCTION_ITEMS, LINUX_FIELDS, WINDOWS_FIELDS, SECURITY_FIELDS
    if kind == 'networks':
        is_sangfor_api = getattr(asset, 'connection_type', '') == 'sangfor_api'
        allowed = set(NETWORK_FIELDS) | {'traffic'}
        if is_sangfor_api:
            # The documented Open API is the complete capability surface.  Keep
            # item_enabled overrides effective instead of returning early here.
            from net.devices.network.sangfor import DEFAULT_ITEMS
            allowed = set(DEFAULT_ITEMS)
        else:
            # Function items require an explicit executable template, not just a type label.
            allowed.update(item for item in NETWORK_FUNCTION_ITEMS if effective.get('commands',{}).get(item) and effective.get('parsers',{}).get(item))
        if getattr(asset, 'connection_type', '') == 'snmp':
            allowed.discard('logs')
    elif kind == 'servers':
        allowed = set(WINDOWS_FIELDS if str(getattr(asset, 'server_type', '')).lower() == 'windows' else LINUX_FIELDS)
    else:
        allowed = set(SECURITY_FIELDS)
        protocol = effective.get('protocol', 'auto')
        has_snmp = bool(effective.get('snmp')) or effective.get('_credentials_identity', hashlib.sha256(b'').hexdigest()) != hashlib.sha256(b'').hexdigest()
        if protocol == 'ping' or (protocol == 'auto' and not getattr(asset, 'api_url', '') and not has_snmp):
            allowed = {'status_data'}
        elif protocol == 'snmp' or (protocol == 'auto' and not getattr(asset, 'api_url', '') and has_snmp):
            allowed = {'device_info', 'status_data'}
        elif normalize_subtype(kind, getattr(asset, 'device_type', '')) == 'access':
            allowed -= {'channel_status', 'storage_status'}
    for item,method in effective.get('item_methods',{}).items():
        if (kind != 'networks' or not is_sangfor_api) and method!='auto' and method in dict(collection_method_choices(kind,item)):
            allowed.add(item)
    allowed -= {item for item,enabled in effective.get('item_enabled',{}).items() if not enabled}
    if kind == 'networks' and getattr(asset, 'connection_type', '') != 'sangfor_api':
        allowed.add('config_info')  # Daily backups remain independent for SSH/SNMP devices.
    return sorted(allowed)


def collection_settings_for_assets(kind, assets):
    from net.models import DeviceCollectionTemplate, DeviceCollectionBinding
    assets = list(assets)
    templates = list(DeviceCollectionTemplate.objects.filter(kind=kind))
    bindings = {str(row.target_id): row for row in DeviceCollectionBinding.objects.filter(
        kind=kind, target_id__in=[asset.pk for asset in assets]).select_related('template')}
    return {str(asset.pk): resolve_collection_settings(kind, asset, templates=templates, bindings=bindings) for asset in assets}


def template_settings(template, *, templates=None):
    """Resolve only the explicitly declared parent chain, preserving field sources."""
    available = {row.pk: row for row in templates} if templates is not None else None
    chain, seen = [], set()
    while template is not None:
        if template.pk in seen:
            raise ValidationError('模板继承关系存在循环。')
        if not template.is_enabled:
            # 停用的模板不该继续往下游供配置：叶子在 rows 里已被过滤掉，父链以前
            # 不检查，导致停用父模板后子模板照样继承它的阈值和命令。
            raise ValidationError({
                'parent': f'父模板「{template.name}」已停用，请先启用或改绑其他模板。'})
        seen.add(template.pk)
        chain.append(template)
        template = (available.get(template.parent_id) if available is not None else template.parent) if template.parent_id else None
    result, sources = {}, {}
    for row in reversed(chain):
        result = merge(result, row.settings)
        for section, values in row.settings.items():
            if isinstance(values, dict):
                for key in values:
                    sources[section + '.' + key] = row.name
    if chain:
        result['_templates'] = [str(row.pk) for row in reversed(chain)]
        result['_rule_sources'] = sources
    return result


def resolve_collection_settings(kind, asset, *, templates=None, bindings=None):
    from net.models import DeviceCollectionTemplate, DeviceCollectionBinding
    vendor = '' if kind == 'servers' else normalize_vendor(getattr(asset,'vendor','') or getattr(asset,'manufacturer',''))
    subtype = normalize_subtype(kind, getattr(asset,'server_type','') if kind=='servers' else getattr(asset,'device_type',''))
    templates = list(templates) if templates is not None else list(DeviceCollectionTemplate.objects.filter(kind=kind))
    rows = {(r.vendor,r.subtype):r for r in templates if r.is_enabled and not r.version_match}
    binding = bindings.get(str(asset.pk)) if bindings is not None else DeviceCollectionBinding.objects.filter(kind=kind,target_id=asset.pk).select_related('template').first()
    # 逐级放宽：精确 → 同厂商任意类型 → 任意厂商同类型 → 通配。
    # 弱电种子模板一律 vendor=''（「全部厂商」），只回退 (vendor,'') 会让填了
    # 海康/大华的设备拿不到种子的 item_enabled/thresholds/snmp_oids。
    leaf = (rows.get((vendor, subtype)) or rows.get((vendor, ''))
            or rows.get(('', subtype)) or rows.get(('', '')))
    version_match = None
    if kind == 'networks':
        leaf, version_match = _version_template(leaf, templates, getattr(asset, 'os_version', '') or '')
    if binding and binding.template_id and binding.template.is_enabled:
        if binding.template.kind != kind:
            raise ValidationError('设备模板类别不匹配。')
        leaf = binding.template
        version_match = {'status': 'explicit', 'version': getattr(asset, 'os_version', '') or ''} if kind == 'networks' else None
    result = template_settings(leaf, templates=templates)
    if version_match is not None:
        result['_version_match'] = version_match
    if binding:
        result = merge(result,binding.overrides)
        sources = result.setdefault('_rule_sources', {})
        for section, values in binding.overrides.items():
            if isinstance(values,dict):
                for key in values:sources[section+'.'+key] = '本设备'
        result['_credentials_identity'] = hashlib.sha256(binding.encrypted_credentials.encode()).hexdigest()
    if kind == 'weakcurrent':
        result.setdefault('_credentials_identity', hashlib.sha256(b'').hexdigest())
    # selected_items 要用 supported_collection_items 按设备能力重算，所以清掉。
    # alert_items 不同：它是「这台设备关掉哪些告警项」的显式配置，没有重算来源，
    # 以前一起 pop 掉，executor 里读 device_alert_items 的分支成了死代码。
    result.pop('selected_items', None)
    if kind=='weakcurrent' or (kind=='networks' and getattr(asset,'connection_type','')=='snmp') or result.get('item_enabled'):
        result['selected_items'] = supported_collection_items(kind,asset,result)
    return result


def attach_live_credentials(kind, target_id, effective):
    from net.models import DeviceCollectionBinding
    result = deepcopy(effective)
    if kind != 'weakcurrent':
        return result
    row = DeviceCollectionBinding.objects.filter(kind=kind,target_id=target_id).first()
    identity = hashlib.sha256((row.encrypted_credentials if row else '').encode()).hexdigest()
    if '_credentials_identity' in result and result['_credentials_identity'] != identity:
        raise ValidationError('SNMP 凭据在任务入队后已变更，请重新创建巡检任务。')
    result['snmp'] = {**result.get('snmp',{}), **decrypt_credentials(row)}
    return result
