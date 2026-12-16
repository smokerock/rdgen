# Run in the customized RustDesk source tree on the Windows x64 runner.
#Requires -Version 7.3
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$name = $env:CLIENT_NAME
$version = $env:MSI_VERSION
$stem = "$name-$version-x64"

python build.py --portable --flutter --skip-portable-pack --hwcodec --vram
Move-Item flutter/build/windows/x64/runner/Release rustdesk
Rename-Item rustdesk/rustdesk.exe "$name.exe"
New-Item -ItemType Directory dist | Out-Null

# Use RustDesk's WiX project to retain its service, upgrade and uninstall actions.
Push-Location res/msi
try {
    $connectionArgs = @()
    if ($env:CONNECTION_TYPE -in @('incoming', 'outgoing')) {
        $connectionArgs = @('--conn-type', $env:CONNECTION_TYPE)
    }
    python preprocess.py --app-name $name --manufacturer $env:COMPANY --version $version --revision-version 0 -d ../../rustdesk @connectionArgs
    nuget restore msi.sln
    msbuild msi.sln -p:Configuration=Release -p:Platform=x64 /p:TargetVersion=Windows10
    Copy-Item Package/bin/x64/Release/en-us/Package.msi "../../dist/$stem.msi"
} finally {
    Pop-Location
}

function Read-MsiProperties([string]$Path) {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $database = $installer.OpenDatabase($Path, 0)
    $view = $database.OpenView('SELECT * FROM Property')
    $view.Execute()
    $properties = @{}
    while ($record = $view.Fetch()) {
        $properties[$record.StringData(1)] = $record.StringData(2)
    }
    $view.Close()
    return $properties
}

$properties = Read-MsiProperties (Get-Item "dist/$stem.msi").FullName
if ($properties.ProductName -cne $name -or $properties.ALLUSERS -ne '1' -or
    $properties.ProductVersion -notin @($version, "$version.0") -or
    $properties.UpgradeCode -ne "{$env:UPGRADE_CODE}") {
    throw 'Unexpected MSI identity, version or installation scope.'
}
Write-Output "Verified per-machine MSI $name $version, UpgradeCode $($properties.UpgradeCode)"
if ($connectionArgs.Count -and $properties.CC_CONNECTION_TYPE -ne $env:CONNECTION_TYPE) {
    throw 'MSI connection type differs from the client profile.'
}

# Build the portable EXE from the same payload.
$manifest = Get-Content res/manifest.xml | Where-Object { $_ -notmatch 'dpiAware' }
Set-Content res/manifest.xml -Value $manifest -Encoding utf8NoBOM
Push-Location libs/portable
try {
    python -m pip install -r requirements.txt
    python generate.py -f ../../rustdesk/ -o . -e "../../rustdesk/$name.exe"
} finally {
    Pop-Location
}
Copy-Item target/release/rustdesk-portable-packer.exe "dist/$stem.exe"
Get-FileHash "dist/$stem.exe", "dist/$stem.msi" -Algorithm SHA256 |
    ForEach-Object { '{0}  {1}' -f $_.Hash.ToLowerInvariant(), (Split-Path $_.Path -Leaf) } |
    Set-Content dist/SHA256SUMS -Encoding ascii
