# jisui-pipeline

本を自炊（裁断・スキャンして PDF 化）した PDF の後処理をまとめたものです。

1. **抜けページの検査** — 各ページに印字されたページ番号を OCR で読み、抜けた番号と、PDF のどこに入るはずかを報告する
2. **ページ番号順への並べ替え** — 表面（奇数）を昇順、裏面（偶数）を降順にスキャンした「束」の並びにも対応する
3. **Markdown・HTML・概要の作成**（スキルの手順。変換ツールは各自の環境のものを使う）

複数枚まとめて紙送りされたり、束の片面をスキャンし忘れたりして、PDF のページが抜けることがあります。そのとき「PDF の何ページ目」ではなく「**本の何ページ目**」が抜けたかを知るための道具です。

## 構成

| 場所 | 内容 |
|---|---|
| `scan-pagecheck/find_missing_pages.py`, `run.bat` | 抜けページの検査 |
| `scan-pagecheck/sort_pages.py`, `run_sort.bat` | ページ番号順の並べ替え |
| `skills/jisui-pipeline/SKILL.md` | 一連の手順（Claude Code のスキル。`~/.claude/skills/` に置いて使う） |

## 必要なもの

- Python 3.10 以上
- `pip install -r requirements.txt`（`pypdfium2`、`Pillow`、`numpy`、`yomitoku`）
- OCR は GPU を推奨します（CUDA 版の `torch` を別途入れる）。CPU でも `--device cpu` で動きますが遅くなります。
- Windows では `run.bat` / `run_sort.bat` を使えます。yomitoku を入れた Python を環境変数 `YOMITOKU_PYTHON` で指定します（未指定なら `python`）。

## 使い方

```powershell
set YOMITOKU_PYTHON=C:\path\to\venv\Scripts\python.exe

scan-pagecheck\run.bat "C:\path\to\book.pdf"                 # 抜けの検査（結果は scan-pagecheck\output\）
scan-pagecheck\run.bat "C:\path\to\book.pdf" --last 330      # 本の最後のページ番号が分かるとき
scan-pagecheck\run_sort.bat "C:\path\to\book.pdf" "C:\path\to\book(1).pdf"   # 追加分もまとめて並べ替え
```

- ページ番号の位置（上部のヘッダー／下部のフッター）は `--zone auto|top|bottom`。既定の auto は、本の中ほどの 20 ページで両方を試して選びます。
- OCR 結果は `output/<PDF名>_pagenumbers*.json` に保存し、2 回目からは再利用します（`--redo` で読み直し）。

## 注意

- 番号の読み取りは OCR です。前付け（目次・扉）は番号が印字されないので、先頭付近の「1 枚足りない」は誤報のことがあります。
- GPU のメモリが足りないと、yomitoku が OCR の失敗をログに出すだけで例外にしないため、「読めない」ページが増えます。未読が異常に多いときは `--redo` で読み直してください。
- 自炊（自分の本を自分で使うための電子化）の範囲で使ってください。スキャン PDF・OCR 結果・書籍の本文は著作物なので、このリポジトリには含めません（`.gitignore`）。
