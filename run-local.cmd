@echo off
rem Frontline Suite - run everything on this PC with plain Python.
rem No Docker and no Node needed. Double-click this file. It will:
rem   1. make a private Python environment in backend\.venv
rem   2. install the libraries, run the automatic tests
rem   3. start the backend in its own window and replay a simulated battle
rem   4. open the web map in your browser
rem Everything it did is written to verify-report.txt next to this file.
setlocal
cd /d "%~dp0"
set "ROOT=%~dp0"
set "REPORT=%ROOT%verify-report.txt"
set "VENV=%ROOT%backend\.venv"
set "FLS_SERVER_TOKENS=us-east-01:dev-token-change-me"

echo Frontline Suite local run, started %DATE% %TIME% > "%REPORT%"

echo [1/6] Looking for Python 3.11, 3.12 or 3.13...
echo.>> "%REPORT%"
echo ===== 1. Python >> "%REPORT%"
set "PY="
rem Take the first one that is the right version AND a normal Windows build. The Python that comes
rem with MSYS2 answers to the same names but has no pip and cannot make a Windows venv.
set "PYTEST=import sys,sysconfig,ensurepip; sys.exit(not ((3,11) <= sys.version_info[:2] <= (3,13) and sysconfig.get_platform().startswith('win')))"
for %%V in ("py -3" python3.13 python3.12 python3.11 python) do if not defined PY (%%~V -c "%PYTEST%" >nul 2>&1 && set "PY=%%~V")
rem Nothing suitable: fall back to whatever exists, so the version check below can explain.
if not defined PY (where python >nul 2>&1 && set "PY=python")
if not defined PY goto nopython
%PY% -c "import sys; print('Python', sys.version.split()[0]); sys.exit(0 if (3,11) <= sys.version_info[:2] <= (3,13) else 1)" >> "%REPORT%" 2>&1
if errorlevel 1 goto badpython
echo RESULT python: PASS >> "%REPORT%"

echo [2/6] Installing libraries into backend\.venv (the first run takes a few minutes)...
echo.>> "%REPORT%"
echo ===== 2. Install >> "%REPORT%"
if not exist "%VENV%\Scripts\python.exe" %PY% -m venv "%VENV%" >> "%REPORT%" 2>&1
if not exist "%VENV%\Scripts\python.exe" goto venvfailed
"%VENV%\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r "%ROOT%backend\requirements.txt" >> "%REPORT%" 2>&1
if errorlevel 1 goto installfailed
echo RESULT install: PASS >> "%REPORT%"

echo [3/6] Running the automatic tests...
echo.>> "%REPORT%"
echo ===== 3. Automatic tests >> "%REPORT%"
cd /d "%ROOT%backend"
"%VENV%\Scripts\python.exe" -m pytest -q -p no:cacheprovider >> "%REPORT%" 2>&1
if errorlevel 1 (echo RESULT tests: FAIL >> "%REPORT%") else (echo RESULT tests: PASS >> "%REPORT%")

echo [4/6] Starting the backend in its own window...
echo.>> "%REPORT%"
echo ===== 4. Backend >> "%REPORT%"
start "Frontline Suite backend - close this window to stop it" /min "%VENV%\Scripts\python.exe" -m uvicorn app.main:app --port 8000 --http h11 --timeout-keep-alive 120
set /a TRIES=0
:waitloop
set /a TRIES+=1
curl -s -o nul http://127.0.0.1:8000/healthz
if not errorlevel 1 goto backendup
if %TRIES% GEQ 30 goto backenddown
timeout /t 2 /nobreak >nul
goto waitloop

:backendup
echo RESULT backend-start: PASS >> "%REPORT%"

echo [5/6] Replaying the simulated battle...
echo.>> "%REPORT%"
echo ===== 5. Replay simulator >> "%REPORT%"
"%VENV%\Scripts\python.exe" tests\replay_simulator.py --out "%ROOT%sitrep_map.png" >> "%REPORT%" 2>&1
if errorlevel 1 (echo RESULT simulator: FAIL >> "%REPORT%") else (echo RESULT simulator: PASS >> "%REPORT%")

echo [6/6] Checking the web map on http://localhost:8000 ...
echo.>> "%REPORT%"
echo ===== 6. Web map >> "%REPORT%"
if not exist "%ROOT%frontend\dist\index.html" echo NOTE: frontend\dist is missing, so there is no web page to serve. Build it with Node (npm install, npm run build in the frontend folder) or use Docker. >> "%REPORT%"
curl -s -o nul -w "RESULT web-page: http %%{http_code}\n" http://127.0.0.1:8000/ >> "%REPORT%" 2>&1
curl -s -o nul -w "RESULT map-picture: http %%{http_code}, %%{size_download} bytes\n" http://127.0.0.1:8000/api/v1/theater/us-east-01/map.png >> "%REPORT%" 2>&1
start "" "http://localhost:8000/?server=us-east-01"
goto done

:nopython
echo RESULT python: FAIL - Python was not found. Install Python 3.11, 3.12 or 3.13 from python.org >> "%REPORT%"
goto done

:badpython
echo RESULT python: FAIL - this needs Python 3.11, 3.12 or 3.13 >> "%REPORT%"
goto done

:venvfailed
echo RESULT install: FAIL - could not create backend\.venv >> "%REPORT%"
goto done

:installfailed
echo RESULT install: FAIL - pip could not install the libraries (details above) >> "%REPORT%"
goto done

:backenddown
echo RESULT backend-start: FAIL - nothing answered on port 8000 after 60 seconds >> "%REPORT%"
goto done

:done
echo Finished %DATE% %TIME% >> "%REPORT%"
echo.
echo ---------------- SUMMARY ----------------
findstr /b /c:"RESULT" /c:"NOTE" "%REPORT%"
echo -----------------------------------------
echo Full report: %REPORT%
echo Web map:     http://localhost:8000
echo To stop:     close the minimized "Frontline Suite backend" window
echo.
pause
