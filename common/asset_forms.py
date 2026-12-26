"""Single-device entry using the inventory import field catalogue."""
from django import forms
from net.data_exchange.inventory_csv import ENTITY_SPECS
from net.secret_masks import MASKED_SECRET, MaskedSecretInput

DEVICE_KINDS = {'networks', 'servers', 'weakcurrent'}
CONNECTION_FIELDS = {'connection_type', 'cli_protocol', 'port', 'username', 'password', 'server_type', 'api_shared_secret',
                     'api_url', 'api_username', 'api_password', 'api_token', 'verify_ssl'}
BASIC_FIELDS = {'name', 'device_name', 'ip', 'device_type', 'vendor', 'os_version'}


class NetworkDeviceForm(forms.ModelForm):
    def clean(self):
        cleaned = super().clean()
        api_mode = cleaned.get('connection_type') == 'sangfor_api'
        inactive = (
            ('port', 'username', 'password', 'snmp_version', 'snmp_port', 'snmp_community',
             'snmp_security_level', 'snmp_username', 'snmp_auth_protocol', 'snmp_auth_password',
             'snmp_priv_protocol', 'snmp_priv_password', 'snmp_context_name', 'snmp_retries')
            if api_mode else ('api_url', 'api_shared_secret', 'verify_ssl')
        )
        for name in inactive:
            self._errors.pop(name, None)
            if self.instance and self.instance.pk:
                cleaned[name] = getattr(self.instance, name)
            else:
                cleaned[name] = self._meta.model._meta.get_field(name).get_default()
        return cleaned


class ServerDeviceForm(forms.ModelForm):
    def clean(self):
        cleaned = super().clean()
        windows = cleaned.get('server_type') == 'windows'
        connection_type = cleaned.get('connection_type') or getattr(self.instance, 'connection_type', '') or 'http_agent'
        if windows:
            if connection_type not in ('http_agent', 'ssh'):
                connection_type = 'http_agent'
            cleaned['connection_type'] = connection_type
            if connection_type == 'ssh':
                inactive = ('api_url', 'api_token', 'verify_ssl')
            else:
                self._reject_token_over_plaintext(cleaned)
                inactive = ('port', 'username', 'password')
        else:
            # Linux 只有 SSH 一种采集方式；隐藏字段即使被禁用或提交了别的值，也落回 SSH。
            cleaned['connection_type'] = 'ssh'
            inactive = ('api_url', 'api_token', 'verify_ssl')
        for name in inactive:
            self._errors.pop(name, None)
            cleaned[name] = self.initial.get(name, self._meta.model._meta.get_field(name).get_default())
        return cleaned

    def _reject_token_over_plaintext(self, cleaned):
        """HTTP 上加 Bearer 令牌，等于把唯一身份凭据明文广播。

        采集地址留空时走的是内置 http://<IP>:9180/inspection，同样明文；所以空地址
        也要按 http 处理。只读采集（无令牌）在 http 下仍然允许。
        """
        token = (cleaned.get('api_token') or '').strip()
        if not token or token == MASKED_SECRET:
            return
        url = (cleaned.get('api_url') or '').strip().lower()
        if not url or url.startswith('http://'):
            self.add_error('api_url', '巡检令牌不能走明文 HTTP：抓包即可取得该令牌并伪造上报。'
                                     '把采集地址改成 https://，或清空令牌只做只读采集。')


def _device_columns(kind):
    spec = ENTITY_SPECS[kind]
    fields = [name for _, name, _ in spec['columns']
              if name in BASIC_FIELDS or name in CONNECTION_FIELDS or name.startswith('snmp_')]
    labels = {name: label for label, name, _ in spec['columns']}
    return spec, fields, labels, spec.get('secret_fields', ())


def _device_form_class(kind, spec, fields, labels, secret_fields):
    form_base = ServerDeviceForm if kind == 'servers' else NetworkDeviceForm if kind == 'networks' else forms.ModelForm
    return forms.modelform_factory(spec['model'], form=form_base, fields=fields, labels=labels,
        widgets={name: MaskedSecretInput(attrs={
            'autocomplete': 'new-password', 'data-secret-mask': 'true',
        }) for name in secret_fields})


def _prepared_form_data(data, spec, fields, secret_fields, instance):
    data = data.copy()
    if instance and instance.pk:
        if 'os_version' in fields and 'os_version' not in data:
            data['os_version'] = instance.os_version or ''
        for name in secret_fields:
            if data.get(name) in (None, ''):
                data[name] = MASKED_SECRET
    for name in fields:
        field = spec['model']._meta.get_field(name)
        if name not in data and field.has_default() and field.get_internal_type() != 'BooleanField':
            if name == 'connection_type' and instance and instance.pk:
                # 旧页面或脚本改其他字段时不带新字段，不能把已保存的 Windows SSH 冲回 Agent。
                data[name] = getattr(instance, name, '') or field.get_default()
            else:
                data[name] = field.get_default()
    return data


def _mask_saved_secrets(form, instance, secret_fields):
    if instance and instance.pk and not form.is_bound:
        for name in secret_fields:
            if getattr(instance, name, ''):
                form.initial[name] = MASKED_SECRET


def _apply_port_limits(form, spec, fields):
    for name, field in form.fields.items():
        if name in {'port', 'snmp_port'}:
            # 留空即用协议默认端口 —— 但这只对「模型列允许 NULL」的字段成立。
            # Server.port 是 NOT NULL 且只有 DB 层 default，Django 的模型校验会
            # 把「表单非必填、模型必填」的空值排除出去，None 一路落到 INSERT，
            # 最后被 IntegrityError 翻译成「请检查 IP 是否已存在」，方向全错。
            model_field = spec['model']._meta.get_field(name)
            nullable = getattr(model_field, 'null', False)
            form.fields[name] = field = forms.IntegerField(
                label=field.label, min_value=1, max_value=65535,
                required=not nullable,
                initial=None if nullable else model_field.get_default(),
            )
        field.widget.attrs['class'] = ('form-check-input' if isinstance(field.widget, forms.CheckboxInput)
                                       else 'form-select' if isinstance(field.widget, forms.Select)
                                       else 'form-control')


def _resolved_choice_columns(form, kind, field_name, choices, current):
    """Map a stored alias onto the canonical option and keep unknown values selectable."""
    from net.devices.collection_profiles import normalize_vendor, normalize_subtype
    resolved = normalize_vendor(current) if field_name == 'vendor' else normalize_subtype(kind, current)
    known = dict(choices)
    if resolved in known:
        # 必须同时改 initial：choices 里放的是归一后的代码，而
        # form.initial 还是 model_to_dict 取到的原始值（h3 / H3C /
        # 华三）。两边对不上，<select> 匹配不到任何一项、退回
        # 「请选择」，用户什么都不改直接保存就把厂商清空了。
        form.initial[field_name] = resolved
        return resolved
    if current not in known:
        choices.append((current, current + '（已有值）'))
    return current


def _apply_column_choices(form, kind, instance):
    if kind not in {'networks', 'weakcurrent'}:
        return
    from net.devices.collection_profiles import vendor_choices, SUBTYPES
    for field_name, options in [('vendor', vendor_choices(kind)), ('device_type', SUBTYPES[kind])]:
        if field_name not in form.fields:
            continue
        choices = [('', '请选择')] + [(value, label) for value, label in options if value]
        current = getattr(instance, field_name, '') if instance else ''
        if current:
            # 台账里的历史值可能是别名或错拼（h3 其实是 h3c）。先归一化，
            # 能对上已知选项就用那个选项——否则「其他」后面会多挂一条裸值，
            # 用户看着像另一家厂商，其实是同一家写了两遍。
            current = _resolved_choice_columns(form, kind, field_name, choices, current)
        original = form.fields[field_name]
        # device_type 原来只是把 Select(choices=...) 挂到 window，服务端
        # 什么都校验不了，乱写的类型也能存进去。换成 ChoiceField 让代码
        # 同时参与校验；历史自由文本已经在 choices 里，不会被拒。
        # device_type 保持原来的 CharField + 自定义 widget：台账允许自由
        # 文本，换成 ChoiceField 会让历史值和中英文混写当场判非法。
        # 这里只修「归一化后的值没回填 initial」这一件事。
        if field_name == 'vendor':
            form.fields[field_name] = forms.ChoiceField(label=original.label, required=original.required,
                choices=choices, initial=form.initial.get(field_name, ''), help_text=original.help_text,
                widget=forms.Select(attrs={'class': 'form-select'}))
        else:
            original.widget = forms.Select(choices=choices, attrs={'class': 'form-select'})


def _apply_network_fields(form, instance):
    form.fields['connection_type'].choices=[('sangfor_api','深信服 AC Open API'),('auto','命令行 + SNMP（默认，缺项自动补充）'),('hybrid','命令行 + SNMP（指标不自动回退）'),('snmp','仅 SNMP 指标 + 命令行配置备份'),('ssh','仅命令行指标 + SNMP 流量')]
    if not instance:form.initial['connection_type']='auto'
    form.fields['connection_type'].help_text='决定命令行与 SNMP 如何分工；逐项采集方式仍以巡检模板为准。'
    form.fields['cli_protocol'].widget.attrs['data-network-cli-protocol']=''
    form.fields['cli_protocol'].help_text='命令行走 SSH 还是 Telnet；SNMP 不受此项影响。'
    form.fields['connection_type'].widget.attrs['data-network-connection']=''
    form.fields['connection_type'].widget.attrs['data-network-new']='true' if not instance else 'false'
    form.fields['vendor'].widget.attrs['data-network-vendor']=''
    form.fields['device_type'].widget.attrs['data-network-device-type']=''
    labels={'cli_protocol':'命令行协议','port':'命令行端口','username':'命令行账号','password':'命令行密码','snmp_version':'SNMP 版本','snmp_community':'读取口令（Community）','snmp_port':'SNMP 端口','snmp_security_level':'安全方式','snmp_username':'SNMPv3 用户名','snmp_auth_protocol':'认证算法','snmp_auth_password':'认证密码','snmp_priv_protocol':'加密算法','snmp_priv_password':'加密密码','snmp_context_name':'上下文名称（通常留空）','snmp_retries':'失败重试次数'}
    for key,label in labels.items():form.fields[key].label=label
    form.fields['port'].widget.attrs.update({'data-network-port':'', 'placeholder':'22'})
    form.fields['port'].help_text='留空按命令行协议取默认：SSH 22、Telnet 23。'
    form.fields['snmp_port'].help_text='留空默认 161。'
    form.fields['snmp_version'].widget.attrs['data-snmp-version']=''
    form.fields['snmp_security_level'].widget.attrs['data-snmp-security']=''
    form.fields['snmp_community'].help_text='与设备上的只读 Community 一致。SNMPv2c 通常只需填写此项，端口默认 161。'
    form.fields['snmp_security_level'].choices=[('noAuthNoPriv','仅用户名'),('authNoPriv','用户名 + 认证'),('authPriv','用户名 + 认证 + 加密')]


def _apply_server_fields(form, instance):
    form.fields['server_type'].widget.attrs['data-server-type'] = ''
    form.fields['connection_type'].label = 'Windows 采集方式'
    form.fields['connection_type'].required = False
    form.fields['connection_type'].widget.attrs['data-server-connection-type'] = ''
    form.fields['connection_type'].help_text = '仅 Windows 可选：Agent 由中心拉取已安装的巡检脚本；SSH 由中心登录 Windows OpenSSH 采集。Linux 固定 SSH。'
    if instance and instance.pk:
        server_type = str(getattr(instance, 'server_type', '') or '').lower()
        initial_connection = 'ssh' if server_type == 'linux' else getattr(instance, 'connection_type', '') or 'http_agent'
        form.initial['connection_type'] = initial_connection
    else:
        form.initial['connection_type'] = 'http_agent'
    form.fields['port'].label = 'SSH 端口'
    form.fields['api_url'].label = '自定义巡检地址（通常留空）'
    form.fields['api_url'].help_text = '默认访问 http://设备IP:9180/inspection；仅改过脚本端口、路径或使用 HTTPS 时填写。'
    form.fields['api_token'].label = '巡检令牌'


def _apply_form_examples(form, kind):
    from common.form_examples import apply_field_examples
    from net.data_exchange.inventory_guidance import DEVICE_EXAMPLES
    apply_field_examples(form, DEVICE_EXAMPLES[kind])
    if 'os_version' in form.fields:
        form.fields['os_version'].label = '系统版本（可选）'


def device_form(kind, data=None, instance=None):
    spec, fields, labels, secret_fields = _device_columns(kind)
    form_class = _device_form_class(kind, spec, fields, labels, secret_fields)
    if data is not None:
        data = _prepared_form_data(data, spec, fields, secret_fields, instance)
    form = form_class(data=data, instance=instance, auto_id='add-device-%s')
    _mask_saved_secrets(form, instance, secret_fields)
    form.fields['ip'] = forms.GenericIPAddressField(label='IP地址', unpack_ipv4=True)
    _apply_port_limits(form, spec, fields)
    _apply_column_choices(form, kind, instance)
    if kind == 'networks':
        _apply_network_fields(form, instance)
    if kind == 'servers':
        _apply_server_fields(form, instance)
    _apply_form_examples(form, kind)
    return form


def preserve_empty_secrets(form):
    """Keep saved credentials when an edit form intentionally leaves them blank."""
    if form.instance._state.adding:
        return
    stored = type(form.instance).objects.get(pk=form.instance.pk)
    for name in form._meta.model._meta.fields:
        if (
            name.name in form.fields
            and isinstance(form.fields[name.name].widget, forms.PasswordInput)
            and form.cleaned_data.get(name.name, None) in (None, '', MASKED_SECRET)
        ):
            original = getattr(stored, name.name)
            form.cleaned_data[name.name] = original
            form.instance.__dict__[name.name] = original


def device_form_sections(form):
    if 'server_type' in form.fields:
        return [
            {'title': '基本信息', 'fields': [form[key] for key in ('name', 'ip', 'server_type', 'os_version')]},
            {'title': 'Windows 采集方式', 'server_type': 'windows', 'fields': [form['connection_type']]},
            {'title': 'SSH 连接', 'connection_type': 'ssh', 'fields': [form[key] for key in ('port', 'username', 'password')]},
            {'title': 'Windows Agent（HTTP 拉取）', 'server_type': 'windows', 'connection_type': 'http_agent',
             'note': '默认使用设备 IP 和 9180 端口；令牌与 Windows 巡检脚本一致。', 'fields': [form['api_token']]},
            {'title': 'Windows Agent 高级连接设置（可选）', 'server_type': 'windows', 'connection_type': 'http_agent',
             'advanced': True, 'expanded': bool(form['api_url'].value()), 'fields': [form[key] for key in ('api_url', 'verify_ssl')]},
        ]
    if 'connection_type' in form.fields:
        def section(title,keys,**kwargs):return {'title':title,'fields':[form[k] for k in keys],**kwargs}
        return [section('基本信息',[k for k in form.fields if k in BASIC_FIELDS]),
            section('巡检连接方式',['connection_type','cli_protocol']),
            section('深信服 AC Open API',['api_url','api_shared_secret','verify_ssl'],network_fields='sangfor_api'),
            section('SNMP 读取设置',['snmp_version'],network_fields='standard'),
            section('SNMPv2c 读取口令',['snmp_community'],snmp_group='v2c',network_fields='standard'),
            section('SNMPv3 身份与安全',['snmp_username','snmp_security_level'],snmp_group='v3',network_fields='standard'),
            section('SNMPv3 认证',['snmp_auth_protocol','snmp_auth_password'],snmp_group='auth',network_fields='standard'),
            section('SNMPv3 加密',['snmp_priv_protocol','snmp_priv_password'],snmp_group='priv',network_fields='standard'),
            section('SNMP 高级参数（通常不用改）',['snmp_port','snmp_retries','snmp_context_name'],advanced=True,expanded=any(form[k].errors for k in ('snmp_port','snmp_retries','snmp_context_name')),network_fields='standard'),
            section('SSH 登录设置',['port','username','password'],network_fields='standard')]
    grouped = {'basic': [], 'connection': []}
    for field in form:
        group = 'basic' if field.name in BASIC_FIELDS else 'connection'
        grouped[group].append(field)
    return [{'title': title, 'fields': grouped[key]} for key, title in
            (('basic', '基本信息'), ('connection', '巡检连接设置'))]
