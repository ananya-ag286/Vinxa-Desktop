# Private stdin protocol. Launched by inspect_m0.py, never by the application.
if ($synthetic -isnot [bool]) { exit 1 }
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,WindowsBase
$walker = [Windows.Automation.TreeWalker]::RawViewWalker
$patterns = @{
    scroll=[Windows.Automation.ScrollPattern]::Pattern
    itemcontainer=[Windows.Automation.ItemContainerPattern]::Pattern
    virtualizeditem=[Windows.Automation.VirtualizedItemPattern]::Pattern
    selectionitem=[Windows.Automation.SelectionItemPattern]::Pattern
    toggle=[Windows.Automation.TogglePattern]::Pattern
}
$process = [Diagnostics.Process]::GetCurrentProcess()
$secret = [guid]::NewGuid().ToString()
$seen = @{}
$bound = $false

function Get-Marker([string]$value) {
    # Local equality only. Never write text, names, identifiers or hashes to a report.
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        return [Convert]::ToBase64String($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($secret + $value)))
    } finally { $sha.Dispose() }
}

function Get-Identity($element) {
    $ids = $element.GetRuntimeId()
    if (!$ids -or $ids.Length -gt 64) { throw 'identity' }
    return ($ids -join ',')
}

function Test-SameNode($one,$two) {
    if ($synthetic) { return (Get-Identity $one) -eq (Get-Identity $two) }
    return [Windows.Automation.Automation]::Compare($one,$two)
}

function Get-RootNode {
    if ($synthetic) { return $fixtureRoot }
    return [Windows.Automation.AutomationElement]::FromHandle([IntPtr]$handle)
}

function Get-Ancestry($element) {
    $roles = @()
    $current = $element
    $document = $null
    $parent = ''
    for ($i = 0; $i -lt 32; $i++) {
        if (!$current) { throw 'scope' }
        $role = $current.Current.ControlType.Id
        if ($i -eq 1) { $parent = Get-Identity $current }
        if ($role -eq 50030 -and !$document) { $document = $current }
        if (Test-SameNode $current $root) {
            if (!$document -or !$parent) { throw 'document' }
            return @{ roles=$roles; parent=$parent; doc=$document }
        }
        # Never walk above a top-level window to look for a match.
        if ($role -eq 50032) { throw 'window' }
        if (!$document) { $roles += [int]$role }
        $current = if ($synthetic) { $current.parent } else { $walker.GetParent($current) }
    }
    throw 'depth'
}

function Get-Context($path) {
    $doc = $path.doc
    if ($bound -and (Get-Identity $doc) -ne $docId) { throw 'changed' }
    if ($doc.Current.IsOffscreen) { throw 'hidden' }
    $v = $null
    $value = ''
    if ($doc.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$v)) {
        $value = $v.Current.Value
    }
    $path.valuePresent = [bool]$value
    return Get-Marker ((Get-Identity $doc) + '|' + $value)
}

function Assert-Binding {
    $live = Get-RootNode
    if (!(Test-SameNode $live $root) -or
        $live.Current.ProcessId -ne $ownerId -or $anchor.Current.IsOffscreen -or
        (Get-Identity $anchor) -ne $anchorId -or
        (Get-Context (Get-Ancestry $anchor)) -cne $context) { throw 'changed' }
}

function Get-Shape([string]$id) {
    if (!$id) { return 'missing' }
    if ($id -match '^[0-9]+$') { return 'numeric' }
    if ($id -match '^[a-z]+$') { return 'letters' }
    if ($id -match '[0-9]') { return 'mixed-digits' }
    return 'other'
}

function Get-Summary($kind,$roles,$id,$node,$parent,$label,$flags,$status) {
    $last = $seen[$kind]
    $result = @{
        roles=$roles; shape=(Get-Shape $id); flags=$flags; hasText=[bool]$label
        changed=$false; replaced=$false; statusChanged=$false; repeated=$false
        sameParent=$false; separate=$false; sameText=$false; distinctIds=$false
        selfMarker=($kind -eq 'self' -and $label -match '(?i)(^|[\s(])(you|self)([\s)]|$)')
    }
    $current = @{ node=$node; parent=$parent; id=''; text=''; status=(Get-Marker $status) }
    if ($id) { $current.id = Get-Marker $id }
    if ($label) { $current.text = Get-Marker $label }
    if ($last) {
        $result.repeated = $true
        $result.replaced = $last.node -ne $node
        $result.changed = [bool]($last.text -and $current.text -and $last.text -cne $current.text)
        $result.statusChanged = $last.status -cne $current.status
    }
    $other = if ($kind -eq 'caption') { $seen['speaker'] } elseif ($kind -eq 'second') { $seen['first'] }
    if ($other) {
        $result.sameParent = $parent -eq $other.parent
        $result.separate = $other.node -ne $node
        $result.sameText = [bool]($current.text -and $current.text -ceq $other.text)
        $result.distinctIds = [bool]($current.id -and $other.id -and $current.id -cne $other.id)
        $result.pairedText = [bool]($other.text -and $current.text)
    }
    $seen[$kind] = $current
    return $result
}

function Get-Probe($q) {
    $kind = $q.kind
    if ($kind -notin @('bind','speaker','caption','first','second','self','indicator','roster','check')) { throw 'command' }
    if ($synthetic) {
        if ($kind -eq 'bind') {
            $script:fixtureRoot = New-FixtureNode 1 50032 $null
            $script:fixtureDoc = New-FixtureNode 2 50030 $fixtureRoot
            $script:fixtureGroup = New-FixtureNode 3 50026 $fixtureDoc
        }
        if ($q.replaced) { $fixtureDoc.key = 999 }
    }
    if ($kind -eq 'bind') {
        if ($bound) { throw 'already bound' }
        $script:handle = [long]$q.hwnd
        $script:ownerId = [int]$q.owner
        $script:root = Get-RootNode
        if ($root.Current.ProcessId -ne $ownerId) { throw 'owner' }
    } else {
        if (!$bound) { throw 'consent' }
        Assert-Binding
        if ($kind -eq 'check') { return @{} }
    }
    # Hit-test a single pre-authorized physical point. Never enumerate a desktop or document.
    $point = [Windows.Point]::new([double]$q.x,[double]$q.y)
    if ($synthetic) {
        if ($q.moved) { $fixtureGroup.key = 456 }
        $item = New-FixtureNode $q.node 50020 $fixtureGroup
        $item.Current.Name = $q.label
        $item.Current.AutomationId = $q.id
        $item.Current.ItemStatus = $q.status
        $item.Current.IsPassword = $q.password
    } else {
        $item = [Windows.Automation.AutomationElement]::FromPoint($point)
    }
    $path = Get-Ancestry $item
    if ($item.Current.IsPassword -or $item.Current.IsOffscreen -or !$path.roles.Count) { throw 'scope' }
    $identity = Get-Context $path
    if ($kind -eq 'bind') {
        $script:docId = Get-Identity $path.doc
        $script:anchor = $item
        $script:anchorId = Get-Identity $anchor
        $script:context = $identity
        $script:bound = $true
        Assert-Binding
        return @{ binding=(Get-Marker ((Get-Identity $root) + '|' + $anchorId + '|' + $context)); valuePresent=$path.valuePresent }
    }
    if ($identity -cne $context) { throw 'changed' }
    # A moving layout requires the operator to re-target, never read a different region.
    if ($q.continuation -and (!$seen[$kind] -or $seen[$kind].parent -ne $path.parent)) { throw 'scope' }
    $flags = @()
    foreach ($key in $patterns.Keys) {
        $pattern = $patterns[$key]
        $found = $null
        if ($pattern -and $item.TryGetCurrentPattern($pattern,[ref]$found)) { $flags += $key.ToLowerInvariant() }
    }
    $label = ''
    $status = ''
    # Only the exact synthetic text leaf directed by the owner, never a container name.
    if ($kind -in @('speaker','caption','first','second','self') -and $path.roles[0] -eq 50020 -and
        ($synthetic -or !$walker.GetFirstChild($item))) {
        $label = $item.Current.Name
    }
    if ($kind -eq 'indicator') { $status = $item.Current.ItemStatus }
    # A newly directed point starts a fresh time series.
    if (!$q.continuation) { $seen.Remove($kind) }
    $summary = Get-Summary $kind $path.roles $item.Current.AutomationId (Get-Identity $item) $path.parent $label $flags $status
    Assert-Binding
    if ((Get-Context (Get-Ancestry $item)) -cne $context) { throw 'changed' }
    return $summary
}

[Console]::Out.WriteLine('READY')
while ($null -ne ($line = [Console]::ReadLine())) {
    try {
        $q = ConvertFrom-Json -InputObject $line
        if (!$bound -and $q.kind -eq 'bind') { $secret = [string]$q.salt }
        $before = $process.TotalProcessorTime.TotalMilliseconds
        $timer = [Diagnostics.Stopwatch]::StartNew()
        $out = Get-Probe $q
        if ($out -isnot [hashtable]) { throw 'bad output' }
        $timer.Stop()
        $process.Refresh()
        $out.ms = $timer.ElapsedMilliseconds
        $out.cpu = [int]($process.TotalProcessorTime.TotalMilliseconds - $before)
        $out.mib = [int]($process.WorkingSet64 / 1MB)
        [Console]::Out.WriteLine((ConvertTo-Json -Compress -Depth 4 -InputObject $out))
    } catch {
        $why = $_.Exception.Message
        if ($why -notin @('changed','identity','hidden','scope','document','window','depth','owner','consent')) { $why = 'worker' }
        [Console]::Out.WriteLine('STOP:' + $why)
        break
    }
}
