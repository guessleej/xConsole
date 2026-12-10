@echo off
cd /d "%~dp0terminal"
"%XC_FAKE_PY%" setup.py %*
