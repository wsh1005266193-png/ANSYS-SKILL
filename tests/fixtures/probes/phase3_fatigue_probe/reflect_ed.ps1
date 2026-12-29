$dir = 'G:\Program Files\ANSYS Inc\v252\Addins\EngineeringData\bin\Win64'
$files = @('Ans.EngineeringData.Material.dll','Ans.EngineeringData.DataModel.dll','Ans.EngineeringData.dll','Ans.EngineeringData.Core.dll','Ans.EngineeringData.Utilities.dll')
$resolve = [System.ResolveEventHandler]{
    param($s, $e)
    $n = (New-Object System.Reflection.AssemblyName($e.Name)).Name + '.dll'
    $p = Join-Path $dir $n
    if (Test-Path $p) { return [System.Reflection.Assembly]::LoadFrom($p) }
    return $null
}
[System.AppDomain]::CurrentDomain.add_AssemblyResolve($resolve)
foreach ($fn in $files) {
    try {
        $a = [System.Reflection.Assembly]::LoadFrom((Join-Path $dir $fn))
        Write-Output ("LOADED " + $a.FullName)
    } catch {
        Write-Output ("ERR " + $fn + " " + $_.Exception.Message)
    }
}
foreach ($a in [System.AppDomain]::CurrentDomain.GetAssemblies() | Where-Object { $_.GetName().Name -match 'EngineeringData' }) {
    try {
        $types = $a.GetTypes()
    } catch {
        $types = $_.Exception.Types
        if (-not $types) { $types = @() }
    }
    foreach ($t in $types) {
        if ($t -and ($t.Name -match 'SNCurve|MaterialPropertyClass|MaterialPropertyDataClass|MaterialVariableClass|MaterialClass|MaterialPropertyCollClass|MaterialPropertyDataCollClass')) {
            Write-Output ("TYPE " + $t.FullName + " in " + $a.GetName().Name)
            $flags = [System.Reflection.BindingFlags]'Public,Instance,Static,DeclaredOnly'
            foreach ($m in $t.GetMembers($flags)) {
                $sig = $m.Name
                try { $sig = $m.ToString() } catch {}
                Write-Output ("   " + $m.MemberType + " " + $sig)
            }
        }
    }
}
