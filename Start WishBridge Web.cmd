@echo off
rem Double-click to open WishBridge's own web app (the React screens) in your browser.
cd /d "%~dp0"
if not exist ".venv\Scripts\wishbridge.exe" (
  echo WishBridge is not installed in this folder yet.
  echo Run:  python -m venv .venv
  echo       .venv\Scripts\python.exe -m pip install -e ".[ai,web]"
  pause
  exit /b 1
)
if not exist "frontend\dist\index.html" (
  echo Building the screens once ^(needs Node.js^)...
  pushd frontend
  call npm install --no-audit --no-fund
  call npm run build
  popd
)
".venv\Scripts\wishbridge.exe" web
pause
