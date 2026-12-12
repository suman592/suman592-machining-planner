# Assemble build\app: embedded Python 3.11 + dependencies + app source + poppler.
# Run from the repo root on Windows with a regular Python 3.11 on PATH (same minor version).
# 3.11: OpenCAMLib (3D finishing) ships wheels up to 3.11; 3.11.9 is the last 3.11 with an embeddable build.
$ErrorActionPreference = "Stop"
$PyVer = "3.11.9"
$root = (Get-Location).Path
$app = Join-Path $root "build\app"
Remove-Item -Recurse -Force build -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force "$app\python", "$app\src", "$app\poppler" | Out-Null

# 1. Embedded Python
Invoke-WebRequest "https://www.python.org/ftp/python/$PyVer/python-$PyVer-embed-amd64.zip" -OutFile build\py.zip
Expand-Archive build\py.zip -DestinationPath "$app\python"
$pth = Get-ChildItem "$app\python\python3*._pth" | Select-Object -First 1
Set-Content $pth.FullName -Encoding ascii -Value @(
  ($pth.BaseName + ".zip"), ".", "Lib\site-packages", "..\src", "import site")

# 2. Dependencies (installed by the host Python into the embedded site-packages)
python -m pip install --upgrade pip
python -m pip install --no-compile --target "$app\python\Lib\site-packages" .
Remove-Item -Recurse -Force "$app\python\Lib\site-packages\mplanner*" -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force "$app\python\Lib\site-packages\bin" -ErrorAction SilentlyContinue

# 3. App source (kept outside site-packages so web\ sits next to mplanner\)
Copy-Item -Recurse mplanner "$app\src\mplanner"
Copy-Item -Recurse web "$app\src\web"
Copy-Item -Recurse docs\licenses "$app\licenses"
Get-ChildItem -Recurse -Directory -Filter __pycache__ "$app\src" | Remove-Item -Recurse -Force

# 4. Poppler (pdftotext) for reading drawings
$rel = Invoke-RestMethod "https://api.github.com/repos/oschwartz10612/poppler-windows/releases/latest" -Headers @{ "User-Agent" = "mplanner-build" }
$zip = ($rel.assets | Where-Object { $_.name -like "*.zip" } | Select-Object -First 1).browser_download_url
Invoke-WebRequest $zip -OutFile build\poppler.zip
Expand-Archive build\poppler.zip -DestinationPath build\poppler-x
$bin = Get-ChildItem -Recurse -Directory build\poppler-x | Where-Object { $_.FullName -like "*Library\bin" } | Select-Object -First 1
Copy-Item -Recurse $bin.FullName "$app\poppler\bin"

"Assembled:"; Get-ChildItem $app
"{0:N0} MB" -f ((Get-ChildItem -Recurse $app | Measure-Object Length -Sum).Sum / 1MB)
