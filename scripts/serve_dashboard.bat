@echo off
REM Serve the dashboard for daily use: the production build, or the dev
REM server if the build fails. `next dev` compiled every route on demand
REM (26 s to first paint on 2026-12-21); the build starts in well under one.
REM For UI work run scripts\run_dashboard.bat instead: it keeps hot reload.
cd /d "%~dp0\..\dashboard"
call npm run build
if errorlevel 1 (call npm run dev) else (call npm run start)
