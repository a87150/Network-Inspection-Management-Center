param([ValidateSet('Lifecycle','StartupFailure','Crash','CrashHost')][string]$Mode='Lifecycle')
$ErrorActionPreference='Stop'
$path=Join-Path $PSScriptRoot '../../agents/server/windows/InspectionHttpService.ps1'
$tokens=$null;$errors=$null
$ast=[Management.Automation.Language.Parser]::ParseFile($path,[ref]$tokens,[ref]$errors)
if ($errors.Count) { throw 'Script parse error' }
$source=$ast.Find({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Get-InspectionServiceHostSource'},$true)
if (-not $source) { throw 'Missing Get-InspectionServiceHostSource' }
Invoke-Expression $source.Extent.Text
# Build and load in %TEMP%: a checkout path trips the remote-assembly guard PowerShell 5.1 applies
# to LoadFile, and loading from memory keeps the fixture removable even when the test fails.
# The crash scenario re-enters this script; the parent owns the fixture directory in that case.
$root = if ($env:INSPECTION_HOST_FIXTURE_ROOT) { $env:INSPECTION_HOST_FIXTURE_ROOT } else { Join-Path ([IO.Path]::GetTempPath()) ('inspection-host-'+[guid]::NewGuid().ToString('N')) }
if (-not (Test-Path -LiteralPath $root)) { New-Item -ItemType Directory -Path $root | Out-Null }
$instance=$null
$start=$null
$stop=$null
try {
    if ($Mode -eq 'Crash') {
        # The host calls Environment.Exit(1) when its child dies, which would also skip this
        # script's cleanup. Run that scenario in a child process and keep the fixture here.
        $shell=(Get-Process -Id $PID).Path
        $outFile=Join-Path $root 'crash.out'
        $errFile=Join-Path $root 'crash.err'
        $previous=$env:INSPECTION_HOST_FIXTURE_ROOT
        $env:INSPECTION_HOST_FIXTURE_ROOT=$root
        try { $proc=Start-Process -FilePath $shell -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File',('"' + $PSCommandPath + '"'),'-Mode','CrashHost') -RedirectStandardOutput $outFile -RedirectStandardError $errFile -PassThru -Wait }
        finally { if ($previous) { $env:INSPECTION_HOST_FIXTURE_ROOT=$previous } else { Remove-Item Env:INSPECTION_HOST_FIXTURE_ROOT -ErrorAction SilentlyContinue } }
        if ($proc.ExitCode -ne 1) { throw ('Host did not terminate the process after a child crash (exit ' + $proc.ExitCode + ')') }
        Write-Output 'PASS actual host terminates the host process after a child crash.'
        return
    }
    $target=Join-Path $root 'InspectionServiceHost.exe'
    if ($PSVersionTable.PSEdition -eq 'Core') {
        # PowerShell 7 rejects -OutputType WindowsApplication and ConsoleApplication, so compile
        # with the in-box .NET Framework compiler and keep the fixture a real WinExe.
        $csc=Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        if (-not (Test-Path -LiteralPath $csc -PathType Leaf)) { throw "Missing C# compiler: $csc" }
        $csharp=Join-Path $root 'InspectionServiceHost.cs'
        [IO.File]::WriteAllText($csharp,(Get-InspectionServiceHostSource))
        & $csc /nologo /target:winexe /reference:System.ServiceProcess.dll ('/out:' + $target) $csharp | Out-Null
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $target -PathType Leaf)) { throw 'Service host compilation failed' }
        Remove-Item -LiteralPath $csharp -Force
    } else {
        Add-Type -TypeDefinition (Get-InspectionServiceHostSource) -Language CSharp -ReferencedAssemblies 'System.ServiceProcess.dll' -OutputAssembly $target -OutputType WindowsApplication
    }
    # Fixture child only. No HTTP listener, OS service or firewall is created.
    $childScript = 'param([switch]$RunService); [Console]::Out.WriteLine("Windows inspection HTTP service listening on port 9180"); Start-Sleep 60'
    if ($Mode -eq 'StartupFailure') { $childScript='param([switch]$RunService); exit 9' }
    if ($Mode -in @('Crash','CrashHost')) { $childScript='param([switch]$RunService); [Console]::Out.WriteLine("Windows inspection HTTP service listening on port 9180"); Start-Sleep 1; exit 9' }
    [IO.File]::WriteAllText((Join-Path $root 'InspectionHttpService.ps1'),$childScript)
    # Reflection runs the actual lifecycle code without registering with SCM. Loading the bytes
    # avoids both the remote-path restriction and a file lock on the compiled host.
    $assembly=[Reflection.Assembly]::Load([IO.File]::ReadAllBytes($target))
    $type=$assembly.GetType('InspectionServiceHost')
    if (-not $type) { throw 'Compiled host has no InspectionServiceHost type' }
    $instance=[Activator]::CreateInstance($type)
    $flags=[Reflection.BindingFlags]'Instance,NonPublic'
    $type.GetField('root',$flags).SetValue($instance,($root+[IO.Path]::DirectorySeparatorChar))
    $start=$type.GetMethod('OnStart',$flags);$stop=$type.GetMethod('OnStop',$flags)
    [object[]]$arguments=,([string[]]@())
    if ($Mode -eq 'StartupFailure') {
        try { $start.Invoke($instance,$arguments); throw 'Expected startup failure' }
        catch { if ($_.Exception.ToString() -notmatch 'Inspection listener did not start') { throw } }
        Write-Output 'PASS actual host rejects child startup failure.'
        return
    }
    try {
        $start.Invoke($instance,$arguments)
        $child=$type.GetField('child',$flags).GetValue($instance)
        $childId=$child.Id
        if ($child.HasExited) { throw 'Child exited before readiness' }
        if ($Mode -eq 'CrashHost') { Start-Sleep -Seconds 5; Write-Output 'HOST_SURVIVED_CHILD_CRASH'; exit 3 }
        $stop.Invoke($instance,@())
        if (Get-Process -Id $childId -ErrorAction SilentlyContinue) { throw 'Stop left orphan child' }
        Write-Output 'PASS actual host compilation, readiness and child shutdown.'
    } finally {
        # A second OnStop after a failed OnStart only reports "service is not running" and would
        # replace the real failure reason, so cleanup stays quiet.
        try { $stop.Invoke($instance,@()) } catch { }
        try { $instance.Dispose() } catch { }
    }
} finally {
    try { Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction Stop }
    catch { Write-Warning ('Fixture directory left at ' + $root + ': ' + $_.Exception.Message) }
}
