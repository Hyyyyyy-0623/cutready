@echo off
setlocal
set "HERE=%~dp0"
set "PYTHONPATH=%HERE%"
set "PYTHONUTF8=1"

if not defined CUTREADY_PYTHON goto :check_dsh
"%CUTREADY_PYTHON%" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
if errorlevel 1 goto :check_dsh
"%CUTREADY_PYTHON%" -m cutready %*
exit /b %errorlevel%

:check_dsh
if not exist "%USERPROFILE%\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe" goto :check_py
"%USERPROFILE%\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
if errorlevel 1 goto :check_py
"%USERPROFILE%\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe" -m cutready %*
exit /b %errorlevel%

:check_py
where py >nul 2>nul
if errorlevel 1 goto :check_python
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
if errorlevel 1 goto :check_python
py -3 -m cutready %*
exit /b %errorlevel%

:check_python
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
if errorlevel 1 goto :no_python
python -m cutready %*
exit /b %errorlevel%

:no_python
echo Python 3.10 or newer was not found.
echo Install Python 3, or set CUTREADY_PYTHON to the full path of python.exe.
exit /b 9009
