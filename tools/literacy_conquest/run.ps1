[CmdletBinding()]
param(
    [string] $Save,
    [string] $GameRoot,
    [string] $Output = 'literacy-conquest.md',
    [ValidateRange(1, 2147483647)][int] $Top = 50,
    [ValidateSet('auto', 'yes', 'no')][string] $Civilized = 'auto',
    [ValidateSet('yes', 'no')][string] $NationalismImperialism = 'no',
    [ValidateSet('jingoism', 'pro_military', 'anti_military', 'pacifism')][string] $WarPolicy = 'jingoism'
)

$ErrorActionPreference = 'Stop'
if (-not $GameRoot) {
    $GameRoot = Join-Path $PSScriptRoot '../..'
}
$GameRoot = (Resolve-Path -LiteralPath $GameRoot).ProviderPath
if (-not $Save) {
    $userdirFile = Join-Path $GameRoot 'userdir.txt'
    if (Test-Path -LiteralPath $userdirFile -PathType Leaf) {
        $profilePath = [IO.File]::ReadAllText($userdirFile).Trim()
        if (-not [IO.Path]::IsPathRooted($profilePath)) {
            $profilePath = Join-Path $GameRoot $profilePath
        }
    } else {
        $profilePath = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Paradox Interactive/Victoria II'
    }
    $Save = Join-Path $profilePath 'save games/save.v2'
}
$Save = (Resolve-Path -LiteralPath $Save).ProviderPath
$Output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
if ([IO.Path]::GetExtension($Output) -ine '.md') {
    throw 'Укажите выходной Markdown-файл с расширением .md.'
}

$workspace = Join-Path ([IO.Path]::GetTempPath()) ('vic2-literacy-' + [Guid]::NewGuid().ToString('N'))
$staged = Join-Path (Split-Path -Parent $Output) ('.literacy-' + [Guid]::NewGuid().ToString('N') + '.tmp')
New-Item -ItemType Directory -Path $workspace | Out-Null
try {
    $sources = 'main.cpp', 'clausewitz.hpp', 'build.cmd'
    $key = ($sources | ForEach-Object {
        (Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $_) -Algorithm SHA256).Hash.Substring(0, 24)
    }) -join '-'
    $cache = Join-Path $env:LOCALAPPDATA 'v2game/literacy'
    New-Item -ItemType Directory -Force -Path $cache | Out-Null
    $binary = Join-Path $cache ($key + '.exe')
    if (-not (Test-Path -LiteralPath $binary -PathType Leaf)) {
        $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
        if (-not (Test-Path -LiteralPath $vswhere -PathType Leaf)) {
            throw 'Установите Visual Studio Build Tools с компонентом «Разработка классических приложений на C++».'
        }
        $vs = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
        if (-not $vs) {
            throw 'Установите инструменты MSVC x64 и Windows SDK через Visual Studio Installer.'
        }
        $oldBuild = $env:VIC2_LITERACY_BUILD
        $oldVcvars = $env:VIC2_LITERACY_VCVARS
        try {
            $env:VIC2_LITERACY_BUILD = $workspace
            $env:VIC2_LITERACY_VCVARS = Join-Path $vs 'VC/Auxiliary/Build/vcvarsall.bat'
            & (Join-Path $PSScriptRoot 'build.cmd')
            if ($LASTEXITCODE -ne 0) {
                throw 'Сборка C++-утилиты завершилась ошибкой.'
            }
        } finally {
            $env:VIC2_LITERACY_BUILD = $oldBuild
            $env:VIC2_LITERACY_VCVARS = $oldVcvars
        }
        try {
            [IO.File]::Move((Join-Path $workspace 'literacy-conquest.exe'), $binary)
        } catch [IO.IOException] {
            if (-not (Test-Path -LiteralPath $binary -PathType Leaf)) { throw }
        }
    }

    $snapshot = Join-Path $workspace 'snapshot.v2'
    # FileShare.Read удерживает исходный файл от записи на время копирования.
    $source = [IO.File]::Open($Save, 'Open', 'Read', 'Read')
    try {
        $copy = [IO.File]::Create($snapshot)
        try { $source.CopyTo($copy) } finally { $copy.Dispose() }
    } finally { $source.Dispose() }
    $hash = (Get-FileHash -LiteralPath $snapshot -Algorithm SHA256).Hash.ToLowerInvariant()
    $saveName = Split-Path -Leaf $Save
    $nativeArgs = @($snapshot, $GameRoot, $hash, $saveName, $staged, '--top', "$Top",
                    '--civilized', $Civilized.ToLowerInvariant(), '--nationalism-imperialism',
                    $NationalismImperialism.ToLowerInvariant(), '--war-policy', $WarPolicy.ToLowerInvariant())
    & $binary @nativeArgs
    if ($LASTEXITCODE -ne 0) {
        throw 'Не удалось рассчитать грамотность и сохранить отчёт.'
    }
    if ([IO.File]::Exists($Output)) {
        [IO.File]::Replace($staged, $Output, $null)
    } else {
        [IO.File]::Move($staged, $Output)
    }
    Write-Output $Output
} finally {
    if ([IO.File]::Exists($staged)) { [IO.File]::Delete($staged) }
    Remove-Item -LiteralPath $workspace -Recurse -Force
}
