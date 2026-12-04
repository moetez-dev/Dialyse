@echo off
setlocal
cd /d "%~dp0"

echo ============================================================
echo  PFA-Dialyse - arret de la plateforme
echo ============================================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\pfa_launcher.ps1" -Action stop %*
set "RC=%ERRORLEVEL%"

echo.
if not "%RC%"=="0" (
  echo L'arret a signale un probleme.
  echo Consultez les journaux dans artifacts\launcher\.
) else (
  echo Arret termine. La base db.sqlite3 et les volumes sont conserves.
  echo Le serveur Ollama n'est arrete que s'il a ete demarre par ce lanceur.
)

if "%~1"=="" pause
exit /b %RC%
