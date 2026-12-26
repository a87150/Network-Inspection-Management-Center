import uuid

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from net.infrastructure.credentials import EncryptedCharField
from net.infrastructure.sanitization import public_connection_url


class Computer(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    computer_name = models.CharField(max_length=255, unique=True)
    os = models.CharField(max_length=255, blank=True, null=True)
    user_name = models.CharField(max_length=255, blank=True, null=True)
    login_account = models.CharField(max_length=255, blank=True, null=True)
    ip_addresses = models.CharField(max_length=1024, blank=True, null=True)
    mac_addresses = models.CharField(max_length=1024, blank=True, null=True)
    os_version = models.CharField(max_length=255, blank=True, null=True)
    os_build = models.CharField(max_length=255, blank=True, null=True)
    system_installed_at = models.CharField(max_length=255, blank=True, null=True)
    last_report_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    manufacturer = models.CharField(max_length=255, blank=True, null=True)
    model = models.CharField(max_length=255, blank=True, null=True)
    serial_number = models.CharField(max_length=255, blank=True, null=True)
    architecture = models.CharField(max_length=255, blank=True, null=True)
    cpu_model = models.CharField(max_length=255, blank=True, null=True)
    cpu_physical_core_count = models.PositiveIntegerField(null=True, blank=True)
    cpu_logical_processor_count = models.PositiveIntegerField(null=True, blank=True)
    memory_total_gb = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    disk_total_gb = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)

    def __str__(self):
        return self.computer_name


# 拓扑角色。device_type 只说「这是台交换机」，分不出它在网络里的位置，而拓扑
# 分层要的正是这个位置。空值表示没标注，由 topology.presentation.network_role
# 回退到按名称和类型猜——旧设备不会因为没填这一栏就画错层。
NETWORK_ROLE_CHOICES = [
    ('', '未标注（按名称自动识别）'),
    ('core_switch', '核心交换机'),
    ('distribution_switch', '汇聚交换机'),
    ('access_switch', '接入交换机'),
    ('firewall', '防火墙'),
    ('router', '路由器'),
    ('access_point', '无线 AP'),
    ('wireless_controller', '无线控制器'),
    ('network_other', '其他网络设备'),
]


def _check_device_enums(instance, kind):
    """校验并就地归一厂商与设备类型。

    台账这两个字段是自由文本（不同类别的取值集合不同，挂不了模型级 choices），
    所以拦截放在 clean()：表单和 CSV 导入都会调 full_clean()，走同一条路。
    认得出的别名顺手改写成代码，写入的就是标准值；认不出的直接报错，不再让
    随便打的字符串进库。
    """
    from net.devices.collection_profiles import enum_error, resolve_enum

    errors = {}
    for field in ('vendor', 'device_type'):
        if not hasattr(instance, field):
            continue
        raw = getattr(instance, field)
        resolved = resolve_enum(kind, field, raw)
        if resolved is None:
            errors[field] = enum_error(kind, field, raw)
        elif resolved != (raw or ''):
            setattr(instance, field, resolved)
    if errors:
        raise ValidationError(errors)


class Network_Device(models.Model):
    # SSH 与 Telnet 是同一个命令行会话的两种传输，互斥；SNMP 是独立的采集通道。
    CLI_PROTOCOL_CHOICES = [('ssh', 'SSH'), ('telnet', 'Telnet')]
    DEFAULT_CLI_PORTS = {'ssh': 22, 'telnet': 23}
    CONNECTION_TYPE_CHOICES = [
        ('ssh', 'SSH'),
        ('snmp', 'SNMP'),
        ('hybrid', 'SSH + SNMP'),
        ('auto', '自动'),
        ('sangfor_api', '深信服 AC Open API'),
    ]
    SNMP_VERSION_CHOICES = [('v2c', 'SNMPv2c'), ('v3', 'SNMPv3')]
    SNMP_SECURITY_LEVEL_CHOICES = [
        ('noAuthNoPriv', 'noAuthNoPriv'),
        ('authNoPriv', 'authNoPriv'),
        ('authPriv', 'authPriv'),
    ]
    SNMP_AUTH_PROTOCOL_CHOICES = [
        ('md5', 'MD5'),
        ('sha1', 'SHA-1'),
        ('sha224', 'SHA-224'),
        ('sha256', 'SHA-256'),
        ('sha384', 'SHA-384'),
        ('sha512', 'SHA-512'),
    ]
    SNMP_PRIV_PROTOCOL_CHOICES = [
        ('des', 'DES'),
        ('aes128', 'AES-128'),
        ('aes192', 'AES-192'),
        ('aes256', 'AES-256'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device_name = models.CharField(max_length=255, blank=True, null=True)
    ip = models.CharField(max_length=255, unique=True)
    device_type = models.CharField(max_length=255, blank=True, null=True)
    network_role = models.CharField(
        '拓扑角色', max_length=32, blank=True, default='', db_default='',
        choices=NETWORK_ROLE_CHOICES,
    )
    model = models.CharField(max_length=255, blank=True, null=True)
    vendor = models.CharField(max_length=255, blank=True, null=True)
    os_version = models.CharField('系统版本（自动采集）', max_length=1024, blank=True, default='', db_default='')
    connection_type = models.CharField(
        max_length=255,
        choices=CONNECTION_TYPE_CHOICES,
        default='auto',
        blank=True,
        null=True,
    )
    cli_protocol = models.CharField(
        '命令行协议', max_length=8, choices=CLI_PROTOCOL_CHOICES,
        default='ssh', blank=True, db_default='ssh',
    )
    # 留空按协议取默认端口（SSH 22 / Telnet 23）；只有填写了才覆盖。
    port = models.PositiveIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(65535)],
    )
    username = models.CharField(max_length=255, blank=True, null=True)
    password = EncryptedCharField(blank=True, null=True)
    snmp_version = models.CharField(
        max_length=3, choices=SNMP_VERSION_CHOICES, default='v2c'
    )
    snmp_port = models.PositiveIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(65535)],
    )
    snmp_community = EncryptedCharField(blank=True, default='')
    snmp_security_level = models.CharField(
        max_length=12,
        choices=SNMP_SECURITY_LEVEL_CHOICES,
        default='noAuthNoPriv',
    )
    snmp_username = models.CharField(max_length=255, blank=True, default='')
    snmp_auth_protocol = models.CharField(
        max_length=6, choices=SNMP_AUTH_PROTOCOL_CHOICES, blank=True, default=''
    )
    snmp_auth_password = EncryptedCharField(blank=True, default='')
    snmp_priv_protocol = models.CharField(
        max_length=6, choices=SNMP_PRIV_PROTOCOL_CHOICES, blank=True, default=''
    )
    snmp_priv_password = EncryptedCharField(blank=True, default='')
    snmp_context_name = models.CharField(max_length=255, blank=True, default='')
    snmp_retries = models.PositiveSmallIntegerField(
        default=1, validators=[MinValueValidator(0), MaxValueValidator(5)]
    )
    api_url = models.URLField(max_length=500, blank=True, default='')
    api_shared_secret = EncryptedCharField(blank=True, default='')
    verify_ssl = models.BooleanField(default=True)
    cpu_model = models.CharField(max_length=255, blank=True, null=True)
    memory_total_gb = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    disk_total_gb = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    port_count = models.PositiveIntegerField(null=True, blank=True)
    vlan_count = models.PositiveIntegerField(null=True, blank=True)
    is_enabled = models.BooleanField(default=True, db_index=True)

    @property
    def effective_cli_protocol(self):
        return self.cli_protocol if self.cli_protocol in self.DEFAULT_CLI_PORTS else 'ssh'

    @property
    def effective_port(self):
        """Explicit port wins; otherwise the protocol default (SSH 22 / Telnet 23)."""
        return self.port or self.DEFAULT_CLI_PORTS[self.effective_cli_protocol]

    @property
    def effective_snmp_port(self):
        return self.snmp_port or 161

    @property
    def effective_connection_type(self):
        return self.connection_type if self.connection_type in {'ssh', 'snmp', 'hybrid', 'auto', 'sangfor_api'} else 'ssh'

    @property
    def uses_snmp(self):
        return self.effective_connection_type in {'snmp', 'hybrid', 'auto'}

    def clean(self):
        super().clean()
        _check_device_enums(self, 'networks')
        if self.effective_connection_type == 'sangfor_api':
            errors = {}
            if not self.api_url:
                errors['api_url'] = '深信服 AC Open API 必须配置 API 地址。'
            if not self.api_shared_secret:
                errors['api_shared_secret'] = '深信服 AC Open API 必须配置共享密钥。'
            if self.api_url:
                from urllib.parse import urlsplit
                try:
                    address = urlsplit(self.api_url)
                    # urlsplit 是惰性的：非法端口要到访问 .port 时才抛，这里提前触发。
                    _ = address.port
                    valid = (address.scheme in {'http', 'https'} and address.hostname
                             and not address.username and not address.password
                             and not address.query and not address.fragment)
                except ValueError:
                    valid = False
                if not valid:
                    errors['api_url'] = '请填写不含账号、密码或查询参数的 HTTP/HTTPS API 根地址，共享密钥请单独填写。'
            if errors:
                raise ValidationError(errors)
            return
        if not self.uses_snmp:
            return
        if self.effective_connection_type == 'auto' and not self.snmp_community and not self.snmp_username:
            return
        if self.snmp_version == 'v2c' and not self.snmp_community:
            raise ValidationError({'snmp_community': 'SNMPv2c 必须配置 Community。'})
        if self.snmp_version != 'v3':
            return
        errors = {}
        if not self.snmp_username:
            errors['snmp_username'] = 'SNMPv3 必须配置用户名。'
        if self.snmp_security_level in {'authNoPriv', 'authPriv'}:
            if not self.snmp_auth_protocol:
                errors['snmp_auth_protocol'] = 'SNMPv3 认证必须配置认证协议。'
            if not self.snmp_auth_password:
                errors['snmp_auth_password'] = 'SNMPv3 认证必须配置认证密码。'
        if self.snmp_security_level == 'authPriv':
            if not self.snmp_priv_protocol:
                errors['snmp_priv_protocol'] = 'SNMPv3 加密必须配置隐私协议。'
            if not self.snmp_priv_password:
                errors['snmp_priv_password'] = 'SNMPv3 加密必须配置隐私密码。'
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f'{self.device_name or "网络设备"} ({self.ip})'


class Server(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255, blank=True, null=True)
    ip = models.CharField(max_length=255, unique=True)
    server_type = models.CharField(
        max_length=20, choices=[('linux', 'Linux'), ('windows', 'Windows')], default='linux',
    )
    connection_type = models.CharField(
        max_length=20,
        choices=[('http_agent', 'Agent（HTTP 拉取）'), ('ssh', 'SSH 主动采集')],
        default='http_agent',
        verbose_name='连接方式',
    )
    os = models.CharField(max_length=255, blank=True, null=True)
    port = models.PositiveIntegerField(default=22)
    username = models.CharField(max_length=255, blank=True, null=True)
    password = EncryptedCharField(blank=True, null=True)
    api_url = models.URLField(max_length=500, blank=True, null=True)
    api_token = EncryptedCharField(blank=True, null=True)
    verify_ssl = models.BooleanField(default=True)
    os_version = models.CharField(max_length=255, blank=True, null=True)
    os_build = models.CharField(max_length=255, blank=True, null=True)
    system_installed_at = models.CharField(max_length=255, blank=True, null=True)
    manufacturer = models.CharField(max_length=255, blank=True, null=True)
    model = models.CharField(max_length=255, blank=True, null=True)
    serial_number = models.CharField(max_length=255, blank=True, null=True)
    # 服务器和 PC 一样不发 LLDP，拓扑上只能靠交换机 MAC 表定位。
    # 和 Computer.mac_addresses 同宽：多网卡时是逗号分隔的一串。
    mac_addresses = models.CharField(max_length=1024, blank=True, null=True)
    architecture = models.CharField(max_length=255, blank=True, null=True)
    cpu_model = models.CharField(max_length=255, blank=True, null=True)
    cpu_physical_core_count = models.PositiveIntegerField(null=True, blank=True)
    cpu_logical_processor_count = models.PositiveIntegerField(null=True, blank=True)
    memory_total_gb = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    disk_total_gb = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    is_enabled = models.BooleanField(default=True, db_index=True)

    @property
    def public_api_url(self):
        return public_connection_url(self.api_url)

    def __str__(self):
        return f'{self.name or self.get_server_type_display()} ({self.ip})'


class WeakCurrentDevice(models.Model):
    """弱电设备：监控、门禁、广播、打印、环境监测等低电压系统设备。

    device_type 保持自由文本，台账里既有代码（camera）也有中文（摄像机）；
    归一化走 net.devices.collection_profiles.normalize_subtype / SUBTYPES，
    这里是唯一的事实来源，不要再在模型上挂一份重复的 choices。
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device_name = models.CharField(max_length=255, blank=True, null=True)
    ip = models.CharField(max_length=255, unique=True)
    device_type = models.CharField(max_length=100, blank=True, null=True)
    model = models.CharField(max_length=255, blank=True, null=True)
    vendor = models.CharField(max_length=255, blank=True, null=True)
    api_url = models.URLField(max_length=500, blank=True, null=True)
    api_username = models.CharField(max_length=255, blank=True, null=True)
    api_password = EncryptedCharField(blank=True, null=True)
    api_token = EncryptedCharField(blank=True, null=True)
    verify_ssl = models.BooleanField(default=True)
    cpu_model = models.CharField(max_length=255, blank=True, null=True)
    memory_total_gb = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    disk_total_gb = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    is_enabled = models.BooleanField(default=True, db_index=True)

    class Meta:
        db_table = 'net_weakcurrentdevice'
        verbose_name = '弱电设备'
        verbose_name_plural = '弱电设备'

    def clean(self):
        _check_device_enums(self, 'weakcurrent')

    @property
    def public_api_url(self):
        return public_connection_url(self.api_url)

    def __str__(self):
        return f'{self.device_name or "弱电设备"} ({self.ip})'
