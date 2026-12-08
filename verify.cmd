@echo off
rem Frontline Suite self-check for Windows.
rem Double-click this file. It builds the Docker images, starts the stack,
rem replays the simulated battle, runs the automatic tests, checks the web map
rem and writes everything to verify-report.txt next to this file.
setlocal
cd /d "%~dp0"
set "REPORT=%~dp0verify-report.txt"

echo Frontline Suite self-check, started %DATE% %TIME% > "%REPORT%"

echo [1/6] Looking for Docker...
echo.>> "%REPORT%"
echo ===== 1. Docker >> "%REPORT%"
docker --version >> "%REPORT%" 2>&1
if errorlevel 1 goto nodocker
docker compose version >> "%REPORT%" 2>&1
if errorlevel 1 goto nodocker
docker info > nul 2>&1
if errorlevel 1 goto notrunning
echo RESULT docker: PASS >> "%REPORT%"

echo [2/6] Building and starting. The first run downloads a lot and can take 5-10 minutes...
echo.>> "%REPORT%"
echo ===== 2. Build and start >> "%REPORT%"
docker compose up --build -d --wait >> "%REPORT%" 2>&1
if errorlevel 1 goto startfailed
echo RESULT build-and-start: PASS >> "%REPORT%"

echo [3/6] Replaying the simulated battle...
echo.>> "%REPORT%"
echo ===== 3. Replay simulator >> "%REPORT%"
docker compose exec -T backend python tests/replay_simulator.py >> "%REPORT%" 2>&1
if errorlevel 1 (echo RESULT simulator: FAIL >> "%REPORT%") else (echo RESULT simulator: PASS >> "%REPORT%")

echo [4/6] Running the automatic tests...
echo.>> "%REPORT%"
echo ===== 4. Automatic tests >> "%REPORT%"
docker compose exec -T backend pytest -q -p no:cacheprovider >> "%REPORT%" 2>&1
if errorlevel 1 (echo RESULT tests: FAIL >> "%REPORT%") else (echo RESULT tests: PASS >> "%REPORT%")

echo [5/6] Checking the web map on http://localhost:8080 ...
echo.>> "%REPORT%"
echo ===== 5. Web map through nginx >> "%REPORT%"
curl -s -o nul -w "RESULT web-page: http %%{http_code}\n" http://localhost:8080/ >> "%REPORT%" 2>&1
curl -s -o nul -w "RESULT api-through-proxy: http %%{http_code}\n" http://localhost:8080/api/v1/theaters >> "%REPORT%" 2>&1
curl -s -o nul -w "RESULT map-picture: http %%{http_code}, %%{size_download} bytes\n" http://localhost:8080/api/v1/theater/us-east-01/map.png >> "%REPORT%" 2>&1

echo [6/6] Collecting container status...
echo.>> "%REPORT%"
echo ===== 6. Containers >> "%REPORT%"
docker compose ps >> "%REPORT%" 2>&1
goto done

:nodocker
echo RESULT docker: FAIL - Docker Desktop is not installed or not on the PATH >> "%REPORT%"
goto done

:notrunning
echo RESULT docker: FAIL - Docker Desktop is installed but not running. Start it and wait for the whale icon to settle. >> "%REPORT%"
goto done

:startfailed
echo RESULT build-and-start: FAIL >> "%REPORT%"
echo.>> "%REPORT%"
echo ===== Diagnostics >> "%REPORT%"
docker compose ps -a >> "%REPORT%" 2>&1
docker compose logs --tail 80 >> "%REPORT%" 2>&1
goto done

:done
echo Finished %DATE% %TIME% >> "%REPORT%"
echo.
echo ---------------- SUMMARY ----------------
findstr /b /c:"RESULT" "%REPORT%"
echo -----------------------------------------
echo Full report: %REPORT%
echo Web map:     http://localhost:8080
echo Stop it with: docker compose down
echo.
pause
