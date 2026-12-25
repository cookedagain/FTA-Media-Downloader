@echo off
setlocal
cd /d "%~dp0"
rem Builds dist\FTA.exe (standalone, windowed, Tkinter bundled).
call "%~dp0FTA.bat" setup || goto fail
set "PY="
if exist "bin\python\python.exe" (
  "bin\python\python.exe" -c "import sys, tkinter; sys.exit(sys.version_info < (3, 12))" >nul 2>nul && set "PY=bin\python\python.exe"
)
if not defined PY (
  py -3 -c "import sys, tkinter; sys.exit(sys.version_info < (3, 12))" >nul 2>nul && set "PY=py -3"
)
if not defined PY (
  python -c "import sys, tkinter; sys.exit(sys.version_info < (3, 12))" >nul 2>nul && set "PY=python"
)
if not defined PY goto fail
:build
%PY% "tools\build_exe.py" || goto fail
if not exist "dist\FTA.exe" goto fail
echo.
echo Done: "%~dp0dist\FTA.exe"
pause
exit /b 0
:fail
echo.
echo Build failed - read the messages above, fix the cause, then run build-fta-exe.bat again.
pause
exit /b 1
