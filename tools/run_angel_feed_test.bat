@echo off
setlocal
cd /d "%~dp0"
cd ..
echo India Trading Desk - Angel One read-only feed test
echo No order-placement features are included.
py -3 -m pip install -r requirements-angel-test.txt
if errorlevel 1 (
  echo Dependency installation failed. Check Python and internet connection.
  pause
  exit /b 1
)
py -3 tools\angel_one_feed_test.py
echo.
pause
