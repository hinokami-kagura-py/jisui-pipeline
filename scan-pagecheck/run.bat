@echo off
rem スキャンした本の PDF から、抜けているページを探す。
rem 使い方: run.bat "PDFのパス" [--last 本の最後のページ番号] [--pages 1-60] [--zone auto|top|bottom] [--redo]
rem yomitoku を入れた Python を環境変数 YOMITOKU_PYTHON で指定する（未指定なら python）。
rem 結果は output\ に <PDF名>_missing_pages.md として保存される。
chcp 65001 >nul
if "%YOMITOKU_PYTHON%"=="" (set "PY=python") else (set "PY=%YOMITOKU_PYTHON%")
"%PY%" -X utf8 "%~dp0find_missing_pages.py" %*
pause
