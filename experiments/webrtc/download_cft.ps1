# P2: download portable Chrome for Testing builds for the revision bisection.
# Branch 158.0.8127: available CfT builds are 0/2/18/36/88/91/107. Opera Neon's Chromium base
# is 158.0.8127.37 (no CfT .37 exists; .36 is the nearest below), Chrome stable is .108
# (.107 is the nearest CfT below). If .36 is fast and .107 is slow, the anomaly was introduced
# in Google builds between those revisions; if .36 is slow too, Opera's own patches/config
# make it fast. Portable zips, no installer, no admin. Run AFTER the interface matrix so the
# download traffic does not perturb measurements.

$ErrorActionPreference = 'Stop'
$dest = 'experiments/webrtc/.local/cft'
New-Item -ItemType Directory -Force -Path $dest | Out-Null
foreach ($version in '158.0.8127.36', '158.0.8127.107') {
  $url = "https://storage.googleapis.com/chrome-for-testing-public/$version/win64/chrome-win64.zip"
  $zip = Join-Path $dest "$version.zip"
  $dir = Join-Path $dest $version
  if (Test-Path (Join-Path $dir 'chrome-win64/chrome.exe')) {
    "chrome $version already present"; continue
  }
  "downloading $url ..."
  Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
  "extracting to $dir ..."
  Expand-Archive -Path $zip -DestinationPath $dir -Force
  Remove-Item $zip
  (Get-Item (Join-Path $dir 'chrome-win64/chrome.exe')).VersionInfo.ProductVersion
}
"done"
