"""Windows server inspection over OpenSSH using a one-shot PowerShell payload."""

import base64
import binascii
import json

from net.infrastructure.collection import CollectionResult, Timer
from net.infrastructure.sanitization import sanitize
from net.infrastructure.ssh_collectors import _connect
from net.infrastructure.windows_collection import windows_collection_result
from net.inspections.selection import WINDOWS_FIELDS


WINDOWS_SSH_COMMAND = 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command -'


_WINDOWS_SSH_SCRIPT = r'''$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Fields = @(__FIELDS__)
$payload = [ordered]@{ collected_at = (Get-Date).ToString('o') }
$collectionErrors = [ordered]@{}

function Add-CollectionError {
    param(
        [System.Collections.IDictionary]$Errors,
        [string]$Field,
        $ErrorRecord
    )
    $message = if ($ErrorRecord -is [System.Management.Automation.ErrorRecord]) {
        $ErrorRecord.Exception.Message
    } elseif ($ErrorRecord -is [System.Exception]) {
        $ErrorRecord.Message
    } else {
        [string]$ErrorRecord
    }
    $message = ($message -replace '[\r\n]+', ' ').Trim()
    if ($message.Length -gt 500) { $message = $message.Substring(0, 500) + '...' }
    if ($message) { $Errors[$Field] = @($Errors[$Field] | Where-Object { $_ }) + $message }
}

if ($Fields -contains 'computer_name') { $payload.computer_name = $env:COMPUTERNAME }

$os = $null
if (($Fields -contains 'system_info') -or ($Fields -contains 'memory')) {
    try {
        $os = Get-CimInstance Win32_OperatingSystem
    } catch {
        if ($Fields -contains 'system_info') { Add-CollectionError $collectionErrors 'system_info' $_ }
        if ($Fields -contains 'memory') { Add-CollectionError $collectionErrors 'memory' $_ }
    }
}
if (($Fields -contains 'system_info') -and $os) {
    try {
        $payload.system_info = [ordered]@{
            caption = $os.Caption
            version = $os.Version
            build_number = $os.BuildNumber
            architecture = $os.OSArchitecture
            last_boot_time = $os.LastBootUpTime
            uptime_seconds = [int64]((Get-Date) - $os.LastBootUpTime).TotalSeconds
        }
    } catch { Add-CollectionError $collectionErrors 'system_info' $_ }
}
if ($Fields -contains 'cpu') {
    try {
        $processors = @(Get-CimInstance Win32_Processor)
        $cpuLoad = ($processors | Measure-Object -Property LoadPercentage -Average).Average
        if ($null -eq $cpuLoad) { throw 'CPU load information is unavailable' }
        $payload.cpu = [ordered]@{
            usage_percent = [math]::Round([double]$cpuLoad, 2)
            logical_processors = ($processors.NumberOfLogicalProcessors | Measure-Object -Sum).Sum
            physical_cores = ($processors.NumberOfCores | Measure-Object -Sum).Sum
            model = (@($processors.Name | Where-Object { $_ } | Select-Object -Unique) -join '; ')
        }
    } catch { Add-CollectionError $collectionErrors 'cpu' $_ }
}
if (($Fields -contains 'memory') -and $os) {
    try {
        $payload.memory = [ordered]@{
            total_bytes = [int64]$os.TotalVisibleMemorySize * 1024
            free_bytes = [int64]$os.FreePhysicalMemory * 1024
            used_percent = [math]::Round((1 - ($os.FreePhysicalMemory / $os.TotalVisibleMemorySize)) * 100, 2)
        }
    } catch { Add-CollectionError $collectionErrors 'memory' $_ }
}
if ($Fields -contains 'storage_status') {
    try {
        $payload.storage_status = @(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | ForEach-Object {
            [ordered]@{
                device = $_.DeviceID
                total_bytes = [int64]$_.Size
                free_bytes = [int64]$_.FreeSpace
                used_percent = if ($_.Size) { [math]::Round((($_.Size - $_.FreeSpace) / $_.Size) * 100, 2) } else { 0 }
            }
        })
    } catch { Add-CollectionError $collectionErrors 'storage_status' $_ }
    try {
        $payload.physical_disks = @(Get-CimInstance Win32_DiskDrive | ForEach-Object {
            [ordered]@{ device = $_.DeviceID; total_bytes = $_.Size }
        })
    } catch {
        # Missing inventory must not discard usable volume utilization evidence.
        $payload.physical_disks = $null
    }
}
if ($Fields -contains 'services') {
    $payload.services = @()
    $serviceErrors = @()
    try {
        $serviceResults = @(Get-Service -ErrorAction Continue 2>&1)
        $serviceErrors = @($serviceResults | Where-Object { ($_ -is [System.Management.Automation.ErrorRecord]) -or ($_ -is [System.Exception]) })
        $services = @($serviceResults | Where-Object { -not (($_ -is [System.Management.Automation.ErrorRecord]) -or ($_ -is [System.Exception])) })
        foreach ($service in $services) {
            try {
                if ($service.StartType -eq 'Automatic' -and $service.Status -ne 'Running') {
                    $payload.services = @($payload.services) + [ordered]@{
                        Name = $service.Name
                        DisplayName = $service.DisplayName
                        Status = $service.Status
                        StartType = $service.StartType
                    }
                }
            } catch { Add-CollectionError $collectionErrors 'services' $_ }
        }
    } catch { Add-CollectionError $collectionErrors 'services' $_ }
    foreach ($serviceError in $serviceErrors) { Add-CollectionError $collectionErrors 'services' $serviceError }
}
if ($Fields -contains 'logs') {
    $payload.logs = @()
    $logErrors = @()
    try {
        $events = @(Get-WinEvent -FilterHashtable @{LogName='System'; Level=1,2,3; StartTime=(Get-Date).AddHours(-24)} -MaxEvents 100 -ErrorAction SilentlyContinue -ErrorVariable +logErrors)
        $payload.logs = @($events | ForEach-Object {
            [ordered]@{ time = $_.TimeCreated; id = $_.Id; provider = $_.ProviderName; level = $_.LevelDisplayName; message = $_.Message }
        })
    } catch {
        if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') { Add-CollectionError $collectionErrors 'logs' $_ }
    }
    foreach ($logError in $logErrors) {
        if ($logError.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') { Add-CollectionError $collectionErrors 'logs' $logError }
    }
}
if ($Fields -contains 'network_info') {
    try {
        $payload.network_info = @(Get-NetIPConfiguration | ForEach-Object {
            [ordered]@{
                interface = $_.InterfaceAlias
                ipv4 = @($_.IPv4Address.IPAddress)
                gateway = @($_.IPv4DefaultGateway.NextHop)
                dns = @($_.DNSServer.ServerAddresses)
            }
        })
    } catch { Add-CollectionError $collectionErrors 'network_info' $_ }
}
if ($collectionErrors.Count) { $payload.collection_errors = $collectionErrors }

$json = $payload | ConvertTo-Json -Depth 8 -Compress
$bytes = [Text.Encoding]::ASCII.GetBytes([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)))
$stdout = [Console]::OpenStandardOutput()
$stdout.Write($bytes, 0, $bytes.Length)
$stdout.Flush()
'''


def _selected_fields(selected_items):
    if selected_items is None:
        return list(WINDOWS_FIELDS)
    requested = set(selected_items)
    return [item for item in WINDOWS_FIELDS if item in requested]


def _windows_ssh_script(selected_items):
    fields = _selected_fields(selected_items)
    return _WINDOWS_SSH_SCRIPT.replace('__FIELDS__', ','.join("'%s'" % field for field in fields))


def _decode_payload(output):
    try:
        encoded = output.decode('ascii')
    except UnicodeDecodeError as exc:
        raise ValueError('Windows SSH 返回的采集数据不是 ASCII 编码') from exc
    encoded = ''.join(encoded.split())
    if not encoded:
        raise ValueError('Windows SSH 未返回采集数据')
    try:
        payload = json.loads(base64.b64decode(encoded, validate=True).decode('utf-8'))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError('Windows SSH 返回的采集数据无法解析') from exc
    if not isinstance(payload, dict):
        raise ValueError('Windows SSH 返回的采集数据不是 JSON 对象')
    return payload


def collect_windows_ssh(server, timeout=12, selected_items=None):
    timer = Timer()
    secrets = tuple(filter(None, (getattr(server, 'password', '') or '', getattr(server, 'api_token', '') or '')))
    try:
        with timer:
            client = _connect(server, timeout)
            try:
                stdin, stdout, stderr = client.exec_command(WINDOWS_SSH_COMMAND, timeout=timeout)
                stdin.write(_windows_ssh_script(selected_items).encode('ascii'))
                stdin.flush()
                stdin.channel.shutdown_write()
                output = stdout.read()
                error = stderr.read().decode('utf-8', errors='replace').strip()
                code = stdout.channel.recv_exit_status()
            finally:
                client.close()
        if code != 0:
            raise RuntimeError(error or f'PowerShell 执行失败（退出码 {code}）')
        if not output.strip():
            raise RuntimeError('Windows SSH 未返回采集数据')
        payload = _decode_payload(output)
        return windows_collection_result(payload, selected_items, secrets=secrets, duration_ms=timer.duration_ms)
    except Exception as exc:
        return CollectionResult(
            False, 'failed', 'Windows SSH 采集失败：' + sanitize(str(exc), secrets=secrets),
            duration_ms=getattr(timer, 'duration_ms', 0),
        )
