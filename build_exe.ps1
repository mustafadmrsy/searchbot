param(
  [string]$OutputDir = "dist",
  [string]$Name = "SearchBot"
)

$ErrorActionPreference = "Stop"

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
.\.venv\Scripts\pyinstaller.exe --noconfirm --clean --name $Name --windowed --onefile --paths src --collect-all playwright --collect-all curl_cffi --collect-all bs4 --collect-all openpyxl --hidden-import=h2 --hidden-import=httpcore --hidden-import=httpx --hidden-import=pydantic --hidden-import=pydantic_settings src\searchbot\gui_app.py

Write-Host "Done. Output: .\dist\$Name.exe"
