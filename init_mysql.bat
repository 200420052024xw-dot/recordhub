@echo off
setlocal
pushd "%~dp0" || exit /b 1

if not exist ".venv\Scripts\python.exe" (
    echo Project virtual environment is missing. Follow the setup in README.md.
    set "EXIT_CODE=1"
    goto finish
)

".venv\Scripts\python.exe" -m recordhub.composition.entrypoint database init
set "EXIT_CODE=%ERRORLEVEL%"
if "%EXIT_CODE%"=="0" (
    echo MySQL tables are ready.
) else (
    echo MySQL initialization failed. See the error above.
)

:finish
popd
pause
exit /b %EXIT_CODE%
