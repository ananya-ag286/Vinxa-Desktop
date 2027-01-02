# Only loaded by the synthetic bridge check and tests. No actual UIA element is instantiated.
function New-FixtureNode($key,$role,$parent) {
    $node = [pscustomobject]@{
        key=[int]$key; parent=$parent
        Current=@{ControlType=@{Id=$role}; ProcessId=77; IsOffscreen=$false}
    }
    Add-Member -InputObject $node -MemberType ScriptMethod -Name GetRuntimeId -Value { return @(42,$this.key) }
    Add-Member -InputObject $node -MemberType ScriptMethod -Name TryGetCurrentPattern -Value {
        param($pattern,$result)
        return $pattern.Id -eq 10004
    }
    return $node
}
