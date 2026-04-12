param(
  [string]$OutputDir = "dist",
  [string]$Name = "SearchBot"
)

$ErrorActionPreference = "Stop"

$exePath = Join-Path (Resolve-Path $OutputDir) "$Name.exe"
try {
  $p = Get-Process -Name $Name -ErrorAction SilentlyContinue
  if ($p) {
    Write-Host "Stopping running $Name.exe..."
    $p | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 600
  }
} catch {}

if (Test-Path $exePath) {
  Write-Host "Removing existing exe: $exePath"
  for ($i = 0; $i -lt 12; $i++) {
    try {
      Remove-Item -LiteralPath $exePath -Force -ErrorAction Stop
      break
    } catch {
      Start-Sleep -Milliseconds 500
      if ($i -eq 11) { throw }
    }
  }
}

Write-Host "[1/4] Creating venv..."
python -m venv .venv

Write-Host "[2/4] Installing dependencies..."
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install pyinstaller

Write-Host "[3/4] Installing Playwright Chromium..."
# Downloads browser binaries so the exe works offline on the target machine.
$env:PLAYWRIGHT_BROWSERS_PATH = "0"
.\.venv\Scripts\python.exe -m playwright install chromium

Write-Host "[4/4] Building exe..."
.\.venv\Scripts\pyinstaller.exe --noconfirm --clean --name $Name --windowed --onefile --paths src --collect-all playwright --collect-all curl_cffi --collect-all bs4 --collect-all openpyxl --collect-all fastapi --collect-all starlette --collect-all uvicorn --hidden-import=h2 --hidden-import=httpcore --hidden-import=httpx --hidden-import=pydantic --hidden-import=pydantic_settings --hidden-import=fastapi --hidden-import=starlette --hidden-import=uvicorn src\searchbot\web_launcher.py

Write-Host "Done. Output: .\dist\$Name.exe"
