@echo off
cd /d "%~dp0"
if not exist venv\ok.txt (
  echo First run: setting up, this takes a few minutes...
  py -3 -m venv venv || goto fail
  venv\Scripts\python -m pip install -r requirements.txt || goto fail
  echo ok> venv\ok.txt
)
venv\Scripts\python ud3_gui.py
if errorlevel 1 goto fail
exit /b 0
:fail
echo.
echo Something went wrong, see above. Python 3.10 or newer is needed, from python.org
pause
