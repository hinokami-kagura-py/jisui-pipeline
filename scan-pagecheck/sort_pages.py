"""スキャンした PDF のページを、本に印字されたページ番号の順に並べ替えた PDF を作る。

  run_sort.bat "A.pdf" ["B.pdf" ...]     複数の PDF（追加スキャン分など）をまとめて並べ替えられる

- ページ番号の読み取りと補正は find_missing_pages.py と同じ（OCR 結果は output\\*_pagenumbers.json を再利用）
- 番号のあるページは番号順。番号が印字されていないページは次のように置く
    * 先頭側（表紙・扉など、前に番号ありのページがない）: 先頭に、元の順のまま
    * 番号ありのページの間（目次など）: 前後の番号の間に等間隔で挟む
    * 束の端・末尾（裏表紙・奥付など）: 最後に、元の順のまま
- 同じ番号が複数ある場合は、入力の順（PDF の指定順→ページ順）に並べ、報告する
- 元の PDF は変更しない。出力は output\\<最初の PDF 名>_sorted.pdf（既にあれば _1, _2 ...）
"""
import argparse
import json
import sys
from pathlib import Path

import pypdfium2 as pdfium

sys.path.insert(0, str(Path(__file__).resolve().parent))
import find_missing_pages as fmp  # noqa: E402


def load_numbers(pdf_path, device, redo, zone="auto"):
    """PDF の各ページの印字番号（OCR、保存済みなら再利用）。戻り値: (ページ数, {ページ: 番号 or None})"""
    total = len(pdfium.PdfDocument(str(pdf_path)))
    fmp.OUT_DIR.mkdir(exist_ok=True)
    zone = fmp.choose_zone(pdf_path, device, zone)
    cache = fmp.cache_path(pdf_path, zone)
    readings = {}
    if cache.exists() and not redo:
        readings = {int(k): v for k, v in json.loads(cache.read_text(encoding="utf-8")).items()}
    todo = [p for p in range(1, total + 1) if p not in readings]
    if todo:
        print(f"{pdf_path.name}: {len(todo)} ページを OCR します", flush=True)
        readings.update(fmp.run_ocr(pdf_path, todo, device, zone))
        cache.write_text(json.dumps(readings, ensure_ascii=False, indent=1), encoding="utf-8")
    return total, {p: readings[p]["num"] for p in range(1, total + 1)}


def place_pages(src, raw, total):
    """1 つの PDF のページを、並べ替え用の位置に振り分ける。
    戻り値: (front, items, end, notes)   items は [(キー, (PDF番号, ページ))]。"""
    step = fmp.detect_step(raw)
    num, notes = fmp.clean_readings(raw, step, total)
    front, items, end = [], [], []
    known = {n for n in num.values() if n is not None}
    p = 1
    while p <= total:
        if num[p] is not None:
            items.append(((float(num[p]),), (src, p)))
            p += 1
            continue
        q = p
        while q <= total and num[q] is None:
            q += 1
        prev = p - 1 if p > 1 else None
        nxt = q if q <= total else None
        if prev is None:
            front += [(src, k) for k in range(p, q)]
        elif nxt is not None and 0 < num[nxt] - num[prev] <= step * (q - p + 3) \
                and num[nxt] - num[prev] >= step * (q - p):
            # 昇順の並びの途中（目次など）。番号の差がページ数にほぼ合うときだけ、間に挟む。
            # 離れすぎているとき（別の束への切れ目にある奥付・広告など）は、最後に置く
            a, b, n = num[prev], num[nxt], q - p
            for i, k in enumerate(range(p, q), 1):       # 前後の番号の間に等間隔で挟む
                items.append((((a + (b - a) * i / (n + 1)),), (src, k)))
        elif nxt is not None and 0 < num[prev] - num[nxt] <= step * (q - p + 3) \
                and num[prev] - num[nxt] >= step * (q - p):
            # 降順の並びの途中（裏面の目次など）。番号の差がページ数にほぼ合うときだけ、間に挟む
            a, b, n = num[prev], num[nxt], q - p
            for i, k in enumerate(range(p, q), 1):
                items.append((((a + (b - a) * i / (n + 1)),), (src, k)))
        else:
            # 番号が 1 つずつ続く並びの途中で終わり、その続きの番号が空いているなら続きとして置く
            # （降順の裏面が p.4 で終わった次の 2 枚＝扉の裏など）。既に使われている番号とぶつかる場合
            # （束の切れ目にある奥付・広告など）は最後に置く
            sign = 0
            if num.get(prev - 1) == num[prev] + step:
                sign = -1
            elif num.get(prev - 1) == num[prev] - step:
                sign = 1
            keys = [num[prev] + sign * step * i for i in range(1, q - p + 1)] if sign else []
            if keys and not any(k in known for k in keys):
                items += [((float(key),), (src, k)) for key, k in zip(keys, range(p, q))]
            else:
                end += [(src, k) for k in range(p, q)]
        p = q
    return front, items, end, notes


def unique_path(path):
    if not path.exists():
        return path
    n = 1
    while (path.parent / f"{path.stem}_{n}{path.suffix}").exists():
        n += 1
    return path.parent / f"{path.stem}_{n}{path.suffix}"


def main():
    ap = argparse.ArgumentParser(description="スキャン PDF をページ番号順に並べ替える")
    ap.add_argument("pdf", nargs="+")
    ap.add_argument("-o", "--output", help="出力 PDF（既定: output\\<最初のPDF名>_sorted.pdf）")
    ap.add_argument("--device", default="cuda", choices=["cuda", "cpu"])
    ap.add_argument("--zone", default="auto", choices=["auto", "top", "bottom"],
                    help="ページ番号の印字位置: top=ヘッダー / bottom=フッター / auto=自動判定（既定）")
    ap.add_argument("--redo", action="store_true", help="保存済みの OCR 結果を使わず読み直す")
    args = ap.parse_args()

    pdfs = [Path(p) for p in args.pdf]
    docs, front, items, end = [], [], [], []
    dropped = filled = corrected = 0
    for src, path in enumerate(pdfs):
        total, raw = load_numbers(path, args.device, args.redo, args.zone)
        docs.append(pdfium.PdfDocument(str(path)))
        f, it, e, notes = place_pages(src, raw, total)
        front += f
        items += it
        end += e
        dropped += len(notes["dropped"])
        filled += len(notes["filled"])
        corrected += len(notes["corrected"])
    # 並べ替え: 番号 → 入力の順（PDF の指定順、ページ順）
    items.sort(key=lambda t: (t[0][0], t[1][0], t[1][1]))
    order = front + [pg for _, pg in items] + end

    out_pdf = Path(args.output) if args.output else fmp.OUT_DIR / f"{pdfs[0].stem}_sorted.pdf"
    out_pdf = unique_path(out_pdf)
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    out = pdfium.PdfDocument.new()
    for src, p in order:
        out.import_pages(docs[src], [p - 1])
    out.save(str(out_pdf))
    chk = len(pdfium.PdfDocument(str(out_pdf)))

    seen = {}
    for key, pg in items:
        if float(key[0]).is_integer():
            seen.setdefault(int(key[0]), []).append(pg)
    dups = {n: v for n, v in seen.items() if len(v) > 1}

    n_in = sum(len(d) for d in docs)
    lines = [f"出力: {out_pdf}",
             f"入力 {n_in} ページ → 出力 {chk} ページ" + ("" if chk == n_in else "  ⚠ ページ数が合いません"),
             f"先頭に置いた番号なしのページ: {len(front)} 枚 / 最後に置いた番号なしのページ: {len(end)} 枚"]
    if end:
        lines.append("  最後に置いたページ（裏表紙・奥付など）: "
                     + "、".join(f"{pdfs[s].name} の {p}" for s, p in end))
    if dups:
        lines.append("同じ番号が複数あるページ（入力の順に並べました）: "
                     + "、".join(f"p.{n}（{len(v)}か所）" for n, v in sorted(dups.items())))
    if corrected or filled or dropped:
        lines.append(f"OCR の補正: 読み間違い {corrected} 件 / 読めなかったが推定 {filled} 件 / 無視 {dropped} 件")
    if seen:
        lo, hi = min(seen), max(seen)
        absent = [n for n in range(lo, hi + 1) if n not in seen]
        lines.append(f"番号ありのページ: p.{lo}〜p.{hi}（{len(seen)} 種類）")
        lines.append("並べ替えた結果で番号が見当たらないページ: " + (", ".join(map(str, absent)) if absent else "なし")
                     + "（番号の無い目次などに当たる分を含む）")
    print("\n" + "\n".join(lines))


if __name__ == "__main__":
    main()
