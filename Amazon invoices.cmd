@echo off
rem Double-click to open the Amazon invoices window.
cd /d "%~dp0"
title Amazon invoices
uv run amazon-invoices ui
if errorlevel 1 pause
