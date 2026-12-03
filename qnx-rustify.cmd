@echo off
rem Runs the checker from any directory:  qnx-rustify doctor | verify | ui | convert
setlocal
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
python -m rustify %*
