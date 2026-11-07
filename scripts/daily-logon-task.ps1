[CmdletBinding()]
param([ValidateSet('Inspect','Install','Disable','Run')][string]$Mode = 'Inspect')
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
$DailyTaskName = 'FeishuPoeBridgeDaily'
try {
    $DailyInput = [Console]::In.ReadToEnd() | ConvertFrom-Json
    $DailySid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $DailyScheduler = New-Object -ComObject Schedule.Service
    $DailyScheduler.Connect()
    $DailyFolder = $DailyScheduler.GetFolder('\')
    function Read-DailyTask {
        try { return $DailyFolder.GetTask($DailyTaskName) }
        catch {
            if (($_.Exception.GetBaseException().HResult -band 0xffff) -eq 2) { return $null }
            throw
        }
    }
    $DailyTask = Read-DailyTask
    if ($Mode -ne 'Inspect') {
        $DailyActualXml = if ($null -eq $DailyTask) { $null } else { $DailyTask.Xml }
        if ($DailyActualXml -cne $DailyInput.expected_xml) { throw 'DAILY_LOGON_TASK_CHANGED' }
        if ($Mode -eq 'Install') {
            [xml]$DailyCandidate = $DailyInput.xml
            $DailyNamespaces = [System.Xml.XmlNamespaceManager]::new($DailyCandidate.NameTable)
            $DailyNamespaces.AddNamespace('t','http://schemas.microsoft.com/windows/2004/02/mit/task')
            $DailyPrincipal = $DailyCandidate.SelectSingleNode('/t:Task/t:Principals/t:Principal',$DailyNamespaces)
            if ($DailyPrincipal.UserId -cne $DailySid -or $DailyPrincipal.LogonType -cne 'InteractiveToken' -or $DailyPrincipal.RunLevel -cne 'LeastPrivilege') { throw 'DAILY_LOGON_USER_CHANGED' }
            $DailyFlags = if ($null -eq $DailyTask) { 2 } else { 4 }
            $null = $DailyFolder.RegisterTask($DailyTaskName,$DailyInput.xml,$DailyFlags,$DailySid,$null,3,$null)
        } elseif ($null -eq $DailyTask) { throw 'DAILY_LOGON_TASK_MISSING' }
        elseif ($Mode -eq 'Disable') { $DailyTask.Enabled = $false }
        elseif ($Mode -eq 'Run') {
            if (-not $DailyTask.Enabled) { throw 'DAILY_LOGON_TASK_DISABLED' }
            if (-not $DailyTask.Definition.Settings.AllowDemandStart) { throw 'DAILY_LOGON_TASK_DEMAND_START_DISABLED' }
            $null = $DailyTask.Run($null)
        }
        $DailyTask = Read-DailyTask
    }
    $DailyResult = @{ok=$true;code='DAILY_LOGON_TASK_READ';user_sid=$DailySid;present=($null -ne $DailyTask)}
    if ($null -ne $DailyTask) {
        function Resolve-DailySid([string]$Identity) {
            if ($Identity -match '^S-1-[0-9-]+$') { return $Identity }
            return ([System.Security.Principal.NTAccount]::new($Identity)).Translate([System.Security.Principal.SecurityIdentifier]).Value
        }
        $DailyDefinition = $DailyTask.Definition
        $DailyTrigger = $DailyDefinition.Triggers.Item(1)
        $DailyContract = @{}
        if ($DailyDefinition.Triggers.Count -in @(1,2) -and $DailyTrigger.Type -eq 9) {
            $DailyContract['Triggers/LogonTrigger/Enabled'] = ([bool]$DailyTrigger.Enabled).ToString().ToLowerInvariant()
            $DailyContract['Triggers/LogonTrigger/UserId'] = Resolve-DailySid $DailyTrigger.UserId
            $DailyContract['Triggers/LogonTrigger/ExecutionTimeLimit'] = $DailyTrigger.ExecutionTimeLimit
        }
        if ($DailyDefinition.Triggers.Count -eq 2 -and $DailyDefinition.Triggers.Item(2).Type -eq 1) {
            $DailyRecoveryTrigger = $DailyDefinition.Triggers.Item(2)
            $DailyContract['Triggers/TimeTrigger/Enabled'] = ([bool]$DailyRecoveryTrigger.Enabled).ToString().ToLowerInvariant()
            $DailyContract['Triggers/TimeTrigger/ExecutionTimeLimit'] = $DailyRecoveryTrigger.ExecutionTimeLimit
            $DailyContract['Triggers/TimeTrigger/Repetition/StopAtDurationEnd'] = ([bool]$DailyRecoveryTrigger.Repetition.StopAtDurationEnd).ToString().ToLowerInvariant()
        }
        $DailyContract['Principals/Principal/UserId'] = Resolve-DailySid $DailyDefinition.Principal.UserId
        $DailyContract['Principals/Principal/RunLevel'] = if ($DailyDefinition.Principal.RunLevel -eq 0) { 'LeastPrivilege' } else { 'HighestAvailable' }
        foreach ($DailyProperty in @('RunOnlyIfNetworkAvailable','Enabled','Hidden','RunOnlyIfIdle','WakeToRun')) {
            $DailyContract['Settings/'+$DailyProperty] = ([bool]$DailyDefinition.Settings.$DailyProperty).ToString().ToLowerInvariant()
        }
        $DailyContract['Settings/AllowStartOnDemand'] = ([bool]$DailyDefinition.Settings.AllowDemandStart).ToString().ToLowerInvariant()
        $DailyContract['Settings/Priority'] = ([int]$DailyDefinition.Settings.Priority).ToString()
        $DailyResult.contract = $DailyContract
        $DailyResult.enabled = [bool]$DailyTask.Enabled
        $DailyResult.task_xml = $DailyTask.Xml
        $DailyResult.state = [int]$DailyTask.State
        $DailyResult.last_task_result = [long]$DailyTask.LastTaskResult
        $DailyResult.last_run_time = $DailyTask.LastRunTime.ToString('o')
    }
    $DailyResult | ConvertTo-Json -Compress -Depth 4
} catch {
    $DailyHresult = $_.Exception.GetBaseException().HResult
    $DailyErrorCode = if (($DailyHresult -band 0xffff) -eq 5) { 'ACCESS_DENIED' } else { 'DAILY_LOGON_TASK_FAILED' }
    @{ok=$false;code=$DailyErrorCode;hresult=$DailyHresult} | ConvertTo-Json -Compress
    exit 2
}
