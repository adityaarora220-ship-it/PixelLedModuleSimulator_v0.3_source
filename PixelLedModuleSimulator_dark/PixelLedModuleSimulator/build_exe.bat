@echo off
REM ----------------------------------------------------------------------------
REM  Pixel LED Module Simulator by Aditya Arora  (pixel-led-sim-v2)
REM  Builds dist\PixelLedModuleSimulator.exe
REM
REM  Runs locally and on GitHub Actions windows runners.
REM  No pause and no prompts. The GUI smoke test is skipped on CI.
REM  Exit code 0 = success, 1 = failure.
REM ----------------------------------------------------------------------------
setlocal EnableExtensions
cd /d "%~dp0" || goto :err

set "PYTHONUTF8=1"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"
set "PIP_NO_INPUT=1"
set "PYTHONPATH=%CD%"
set "EXE=dist\PixelLedModuleSimulator.exe"
set "SMOKE_DIR=%TEMP%\pixel_sim_smoke"

echo [1/5] Python environment
python --version || goto :err
if not exist ".venv\Scripts\activate.bat" (
    python -m venv .venv || goto :err
)
call ".venv\Scripts\activate.bat" || goto :err
python -m pip install --upgrade pip || goto :err
pip install -r requirements.txt pyinstaller || goto :err

echo [2/5] Engine self-test
set "SELFTEST="
if exist "tests\selftest.py" set "SELFTEST=tests\selftest.py"
if not defined SELFTEST if exist "selftest.py" set "SELFTEST=selftest.py"
if not defined SELFTEST (
    echo ERROR: no self-test found. Expected tests\selftest.py or selftest.py
    goto :err
)
echo Running %SELFTEST%
python "%SELFTEST%" || goto :err

echo [3/5] Packaging with PyInstaller
if exist "%EXE%" del /q "%EXE%"
python -m PyInstaller --noconfirm --clean --onefile --windowed --name PixelLedModuleSimulator ^
    --collect-all shapely --hidden-import ezdxf.acc ^
    --exclude-module matplotlib --exclude-module scipy ^
    --exclude-module PySide6 --exclude-module PyQt5 --exclude-module PyQt6 ^
    app.py || goto :err

echo [4/5] Verifying output
if not exist "%EXE%" (
    echo ERROR: %EXE% was not created.
    goto :err
)
echo Found %CD%\%EXE%

echo [5/5] Smoke test of the built exe
if defined GITHUB_ACTIONS goto :skip_smoke_ci
if defined CI goto :skip_smoke_ci
if not exist "samples\sample_letters.dxf" goto :skip_smoke_nosample
if exist "%SMOKE_DIR%" rmdir /s /q "%SMOKE_DIR%"
start /wait "" "%EXE%" --smoke-test "samples\sample_letters.dxf" --smoke-dir "%SMOKE_DIR%"
if errorlevel 1 (
    echo ERROR: the built exe failed its smoke test. See "%SMOKE_DIR%\smoke_result.txt"
    goto :err
)
echo Smoke test passed.
goto :done

:skip_smoke_ci
echo CI environment detected - GUI smoke test skipped.
goto :done

:skip_smoke_nosample
echo samples\sample_letters.dxf not found - smoke test skipped.
goto :done

:done
echo.
echo BUILD OK: %CD%\%EXE%
exit /b 0

:err
echo.
echo BUILD FAILED - see messages above.
exit /b 1
