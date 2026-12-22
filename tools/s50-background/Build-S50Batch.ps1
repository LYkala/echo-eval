[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$OriginalTool,
    [Parameter(Mandatory)][string]$AndroidJar,
    [Parameter(Mandatory)][string]$D8Jar,
    [Parameter(Mandatory)][string]$JdkHome,
    [Parameter(Mandatory)][string]$BuildDir,
    [Parameter(Mandatory)][string]$Output
)
$ErrorActionPreference = 'Stop'

$original = (Resolve-Path -LiteralPath $OriginalTool).Path
$android = (Resolve-Path -LiteralPath $AndroidJar).Path
$d8 = (Resolve-Path -LiteralPath $D8Jar).Path
$javac = Join-Path $JdkHome 'bin/javac.exe'
$java = Join-Path $JdkHome 'bin/java.exe'
$work = Join-Path $BuildDir ('compile-' + [guid]::NewGuid().ToString('N'))
$stubs = Join-Path $work 'stubs'
$classes = Join-Path $work 'classes'
$dex = Join-Path $work 'dex'
New-Item -ItemType Directory -Path $stubs,$classes,$dex -Force | Out-Null

$sdk = @('aisf-base-communication.jar','aisf-base-text.jar','aisf-base-sdk.jar') |
    ForEach-Object { (Resolve-Path -LiteralPath (Join-Path $original "lib/$_")).Path }
$stubSources = (Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot 'compile-only') -Recurse -Filter '*.java').FullName
& $javac --release 8 -encoding UTF-8 -classpath ((@($android) + $sdk) -join ';') -d $stubs @stubSources
if ($LASTEXITCODE -ne 0) { throw '编译接口声明失败' }

$classpath = (@($android,$stubs) + $sdk) -join ';'
& $javac --release 8 -encoding UTF-8 -g -classpath $classpath -d $classes (Join-Path $PSScriptRoot 'src/S50Batch.java')
if ($LASTEXITCODE -ne 0) { throw '编译测试 APK 源码失败' }

Add-Type -AssemblyName System.IO.Compression.FileSystem
$stubJar = Join-Path $work 'compile-only.jar'
[System.IO.Compression.ZipFile]::CreateFromDirectory($stubs,$stubJar)
$dexArguments = @('-cp',$d8,'com.android.tools.r8.D8','--debug','--min-api','31','--lib',$android,'--output',$dex)
foreach ($item in (@($stubJar) + $sdk)) { $dexArguments += @('--classpath',$item) }
$dexArguments += (Get-ChildItem -LiteralPath $classes -Recurse -Filter '*.class').FullName
& $java @dexArguments
if ($LASTEXITCODE -ne 0) { throw 'D8 生成 classes.dex 失败' }

$template = [System.IO.Compression.ZipFile]::OpenRead((Join-Path $original 'S50Batch.apk'))
$destination = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
$tempApk = Join-Path $work 'S50Background-unsigned.apk'
try {
    $manifest = $template.GetEntry('AndroidManifest.xml')
    if (!$manifest) { throw '原包缺少 AndroidManifest.xml' }
    $apk = [System.IO.Compression.ZipFile]::Open($tempApk,[System.IO.Compression.ZipArchiveMode]::Create)
    try {
        $resources = $template.GetEntry('resources.arsc')
        if ($resources) {
            $sourceStream = $resources.Open()
            $destStream = $apk.CreateEntry('resources.arsc',[System.IO.Compression.CompressionLevel]::NoCompression).Open()
            try { $sourceStream.CopyTo($destStream) } finally { $destStream.Dispose(); $sourceStream.Dispose() }
        }
        $sourceStream = $manifest.Open()
        $destStream = $apk.CreateEntry('AndroidManifest.xml').Open()
        try { $sourceStream.CopyTo($destStream) } finally { $destStream.Dispose(); $sourceStream.Dispose() }
        [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
            $apk,(Join-Path $dex 'classes.dex'),'classes.dex'
        ) | Out-Null
    } finally {
        $apk.Dispose()
    }
} finally {
    $template.Dispose()
}
Copy-Item -LiteralPath $tempApk -Destination $destination -Force
Get-FileHash -LiteralPath $destination -Algorithm SHA256
