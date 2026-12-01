@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if not errorlevel 1 (
  py -3 -c "import sys" >nul 2>nul
  if not errorlevel 1 (
    py -3 -c "import xxhash" >nul 2>nul || py -3 -m pip install -r requirements.txt
    if errorlevel 1 (
      pause
      goto :end
    )
    py -3 "%~dp0server.py" %*
    if errorlevel 1 pause
    goto :end
  )
)

where python >nul 2>nul
if not errorlevel 1 (
  python -c "import sys" >nul 2>nul
  if not errorlevel 1 (
    python -c "import xxhash" >nul 2>nul || python -m pip install -r requirements.txt
    if errorlevel 1 (
      pause
      goto :end
    )
    python "%~dp0server.py" %*
    if errorlevel 1 pause
    goto :end
  )
)

set "PYEXE="
for /d %%D in ("%USERPROFILE%\.dsh\dsh-runtimes\*") do (
  if exist "%%D\dependencies\python\python.exe" set "PYEXE=%%D\dependencies\python\python.exe"
)
if defined PYEXE (
  "%PYEXE%" -c "import xxhash" >nul 2>nul || "%PYEXE%" -m pip install -r requirements.txt
  if errorlevel 1 (
    pause
    goto :end
  )
  "%PYEXE%" "%~dp0server.py" %*
  if errorlevel 1 pause
  goto :end
)

echo.
echo Python 3 was not found.
echo Install Python, or launch this from the DeepSeek Harness runtime.
echo.
pause

:end
endlocal
