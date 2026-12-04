@echo off
setlocal
cd /d "%~dp0"

echo ============================================================
echo  PFA-Dialyse - demarrage de la plateforme
echo ============================================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\pfa_launcher.ps1" -Action start %*
set "RC=%ERRORLEVEL%"

echo.
if not "%RC%"=="0" (
  echo Le demarrage a signale un probleme.
  echo Consultez les journaux dans artifacts\launcher\.
) else (
  echo Demarrage termine. La base db.sqlite3 et les volumes sont conserves.
)

rem Pause uniquement en lancement interactif (double-clic, sans argument).
if "%~1"=="" pause
exit /b %RC%
