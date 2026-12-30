$ErrorActionPreference = "Stop"
$version = "45.8.3"
$base = "https://github.com/electron/electron/releases/download/v$version"
New-Item -ItemType Directory -Force .build | Out-Null
curl.exe -fsSL "$base/SHASUMS256.txt" -o .build/checksums.txt
if ($LASTEXITCODE) {throw 'Checksum index unavailable'}
foreach ($platform in 'win32-x64','darwin-arm64','darwin-x64') {
    $file = "electron-v$version-$platform.zip"
    $expected = ((Get-Content .build/checksums.txt | Where-Object { $_.EndsWith("*$file") }) -split ' ')[0]
    if (!$expected) {throw "Unknown release $file"}
    $out = ".build/$file"
    $retries = 0
    $rate = 0
    $caps = [Collections.Generic.Stack[double]]::new()
    $last = Get-Date
    while (!(Test-Path $out) -or (Get-FileHash $out -Algorithm SHA256).Hash -ne $expected) {
        $limit = @()
        if ($rate) {$limit = @('--limit-rate', "$rate")}
        $speed = curl.exe -fsSL -C - --speed-limit 1024 --speed-time 60 --connect-timeout 25 @limit "$base/$file" -o $out -w '%{speed_download}'
        $code = $LASTEXITCODE
        Write-Output "$file  $speed B/s  curl=$code  retries=$retries  cap=$rate"
        if (!$code) {
            if ((Get-FileHash $out -Algorithm SHA256).Hash -ne $expected) {throw 'Checksum mismatch'}
            break
        }
        if ($code -notin 18,28,35,52,55,56,92 -or $retries -ge 12) {throw "Download failed $code"}
        while ($caps.Count -and ((Get-Date) - $last).TotalSeconds -ge 300) {
            $rate = $caps.Pop()
            $last = $last.AddSeconds(300)
            $retries = 0
        }
        $last = Get-Date
        $retries++
        if ($retries % 3 -eq 0) {
            $before = if ($rate) {$rate} else {[double]$speed}
            if ($before -gt 1MB) {
                $caps.Push($rate)
                $rate = [Math]::Max(1MB,[int]($before * 0.8))
                Write-Output "Lowering $before to $rate B/s"
            }
        }
        Start-Sleep -Seconds 2
    }
    Write-Output "verified $file"
}

