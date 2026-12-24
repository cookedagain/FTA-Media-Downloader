@echo off
setlocal
cd /d "%~dp0"
rem FTA - Media Downloader launcher (portable)
rem FTA-bat-version: 1.1.2
rem Double-click to start. First run downloads a portable Python into bin\python;
rem the app then sets up its helper tools. "FTA.bat setup" only prepares Python.

set "PY_URL=https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.12.16+20261201-x86_64-pc-windows-msvc-install_only.tar.gz"
set "PY_SHA256=67d952ecde2c1e0b8d1ccc2912944e44399a7b6d67e5d23184d63c8ae6e8f4fa"
set "APP=fta_app.py"

if not exist "%APP%" (
  echo Extract the whole zip to a normal folder on this PC, then run FTA.bat again.
  pause
  exit /b 1
)

call :findpython
if defined PYW goto start
call :getpython
if not defined PYW goto fail

:start
if /i "%~1"=="setup" exit /b 0
start "" %PYW% "%APP%"
exit /b 0

:findpython
set "PY="
set "PYW="
if exist "bin\python\python.exe" (
  "bin\python\python.exe" -c "import sys, tkinter; sys.exit(sys.version_info < (3, 12))" >nul 2>nul && goto usebundled
)
py -3 -c "import sys, tkinter; sys.exit(sys.version_info < (3, 12))" >nul 2>nul && set "PY=py -3" && set "PYW=pyw -3" && exit /b 0
python -c "import sys, tkinter; sys.exit(sys.version_info < (3, 12))" >nul 2>nul && set "PY=python" && set "PYW=pythonw" && exit /b 0
exit /b 0

:usebundled
set "PY=bin\python\python.exe"
set "PYW=bin\python\pythonw.exe"
if not exist "bin\python\pythonw.exe" set "PYW=bin\python\python.exe"
exit /b 0

:getpython
echo First run: setting up Python in bin\python ...
if not exist "bin" mkdir "bin"
where curl >nul 2>nul || exit /b 1
curl.exe -fL --progress-bar -o "bin\python.tar.gz" "%PY_URL%" || exit /b 1
certutil -hashfile "bin\python.tar.gz" SHA256 > "%TEMP%\fta-py-hash.txt" || exit /b 1
findstr /i /c:"%PY_SHA256%" "%TEMP%\fta-py-hash.txt" >nul || exit /b 1
if exist "bin\python" rd /s /q "bin\python"
tar -xzf "bin\python.tar.gz" -C "bin" || exit /b 1
del "bin\python.tar.gz" >nul 2>nul
del "%TEMP%\fta-py-hash.txt" >nul 2>nul
"bin\python\python.exe" -c "import sys, tkinter; sys.exit(sys.version_info < (3, 12))" >nul 2>nul || exit /b 1
call :usebundled
exit /b 0

:fail
echo Couldn't set up Python - check your internet connection, or install Python from python.org with tcl/tk ticked, then run FTA.bat again.
pause
exit /b 1
