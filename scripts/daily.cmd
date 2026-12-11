@echo off
REM nbafa gunluk calistirma - Windows Gorev Zamanlayici bunu cagirir.
REM Bu dosyanin bir ust klasoru depo kokudur.
setlocal
cd /d "%~dp0.."
if not exist logs mkdir logs
set PYTHONIOENCODING=utf-8
REM Gorev Zamanlayici PATH'i eksik olabilir: uv'nin varsayilan kurulum yeri
set PATH=%USERPROFILE%\.local\bin;%PATH%
echo ==== %DATE% %TIME% ==== >> logs\daily.log
uv run --frozen nbafa daily >> logs\daily.log 2>&1
set RC=%ERRORLEVEL%
echo cikis kodu: %RC% >> logs\daily.log
exit /b %RC%
