@echo off
rem スキャンした PDF を、本に印字されたページ番号の順に並べ替える。複数の PDF（追加スキャン分）も指定できる。
rem 使い方: run_sort.bat "A.pdf" ["B.pdf" ...] [-o 出力.pdf] [--zone auto|top|bottom] [--redo]
rem yomitoku を入れた Python を環境変数 YOMITOKU_PYTHON で指定する（未指定なら python）。
rem 出力は output\<最初のPDF名>_sorted.pdf（元の PDF は変更しない）。
chcp 65001 >nul
if "%YOMITOKU_PYTHON%"=="" (set "PY=python") else (set "PY=%YOMITOKU_PYTHON%")
"%PY%" -X utf8 "%~dp0sort_pages.py" %*
pause
