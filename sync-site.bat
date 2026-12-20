@echo off
rem Sync tools marked "public: true" to the public /tools/ page. Tools already listed there stay listed.
rem   sync-site.bat --dry-run   shows what would change
rem The FTP password comes only from the TOOLHUB_FTP_PASSWORD environment variable.
cd /d "%~dp0"
if "%TOOLHUB_FTP_PASSWORD%"=="" (
  echo TOOLHUB_FTP_PASSWORD is not set. Run once:  setx TOOLHUB_FTP_PASSWORD "your-ftp-password"
  echo then open a new window and run this again.
  pause
  exit /b 1
)
.venv\Scripts\python export_site.py --sync %*
pause
