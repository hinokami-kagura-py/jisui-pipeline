"""スキャンした本の PDF から、抜けているページ（本に印字されたページ番号）を探す。

仕組み
  1. 各ページの上部（ヘッダー帯）を OCR（yomitoku）して、印字されたページ番号を読む
  2. OCR の読み間違い・読めなかったページを、前後のページと番号が一直線に並ぶ範囲から補正する
  3. 補正後の番号の集合から「あるはずなのに無い番号」を洗い出し、番号なしの扉などの分を差し引く
  4. 抜けた番号が PDF のどのページの前後にあるべきかも示す
     （表面（奇数）を昇順、裏面（偶数）を降順にスキャンした並びにも対応）

使い方（yomitoku の venv で実行する）
  run.bat "C:\\...\\book.pdf"
  run.bat "C:\\...\\book.pdf" --last 330        # 本の最後のページ番号が分かるとき（末尾の抜けも見つかる）
  run.bat "C:\\...\\book.pdf" --pages 1-60      # 一部だけ試す
OCR 結果は output\\<PDF名>_pagenumbers.json に保存し、2回目からはそれを使う（--redo で読み直し）。
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path

import pypdfium2 as pdfium

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "output"

STRIP_BOTTOM = 0.10       # ヘッダー帯: ページ上端から 10% まで
RENDER_SCALE = 2.0        # 578pt 幅のページで約 1157px
MAX_WINDOW = 8            # 誤読の補正に使う、前後のページの最大の離れ（PDF ページ数）
FULLWIDTH = str.maketrans("０１２３４５６７８９", "0123456789")

RE_ONLY = re.compile(r"^[\W_]*(\d{1,3})[\W_]*$")            # 「17」「―17―」
RE_HEAD = re.compile(r"^(\d{1,3})\s+\D")                    # 「17 読書技術と積極性」
RE_TAIL = re.compile(r"\D\s+(\d{1,3})$")                    # 「読書技術と積極性 18」


# ---------- OCR ----------
def points_bbox(points):
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def read_header_number(ocr, img_bgr, zone="top"):
    """ヘッダー（zone=top）またはフッター（zone=bottom）の帯の画像から、ページ番号らしい数字を1つ選ぶ。
    戻り値: (番号 or None, 候補の一覧)"""
    results, _ = ocr(img_bgr)
    h, w = img_bgr.shape[:2]
    cands = []
    for word in results.words:
        text = word.content.translate(FULLWIDTH).strip()
        x0, y0, x1, y1 = points_bbox(word.points)
        for kind, rx in (("only", RE_ONLY), ("head", RE_HEAD), ("tail", RE_TAIL)):
            m = rx.match(text)
            if m:
                cands.append({"num": int(m.group(1)), "kind": kind, "text": text,
                              "x": round((x0 + x1) / 2 / w, 3), "y": round((y0 + y1) / 2 / h, 3),
                              "score": round(float(getattr(word, "rec_score", 0) or 0), 3)})
                break
    if not cands:
        return None, cands
    # 数字だけの語を優先し、その中で帯の外側（上なら最も上、下なら最も下）にあるものを採る
    cands.sort(key=lambda c: (c["kind"] != "only", c["y"] if zone == "top" else -c["y"]))
    return cands[0]["num"], cands


def make_ocr(device):
    from yomitoku import OCR
    return OCR(device=device)


def content_box(img):
    """スキャン画像の中でページの内容（文字・図）がある範囲 (x0, y0, x1, y1)。
    判型が小さい本は用紙の一部（上半分など）にしか写らないので、用紙の割合ではなく内容を基準にする。"""
    import numpy as np
    g = img.convert("L")
    w, h = g.size
    small = np.asarray(g.resize((max(1, w // 4), max(1, h // 4))))
    sh, sw = small.shape
    m = int(sw * 0.04)                       # 用紙の左右の縁（影）は無視する
    a = small[:, m:sw - m] < 215
    ys = np.where(a.sum(1) >= 3)[0]
    xs = np.where(a.sum(0) >= 3)[0]
    if len(ys) == 0 or len(xs) == 0:
        return 0, 0, w, h
    return (xs[0] + m) * 4, ys[0] * 4, (xs[-1] + m) * 4, ys[-1] * 4


def strip_box(img, zone):
    """ヘッダー（top）またはフッター（bottom）の帯。内容の上端／下端から高さの 12%（最低でも用紙の 4%）。"""
    w, h = img.size
    x0, y0, x1, y1 = content_box(img)
    if y1 - y0 < h * 0.15:                   # ほぼ白紙・内容が少ないページは用紙の割合に戻す
        return (0, 0, w, int(h * STRIP_BOTTOM)) if zone == "top" else (0, int(h * (1 - STRIP_BOTTOM)), w, h)
    band = max(int((y1 - y0) * 0.12), int(h * 0.04))
    # 小さく薄いページ番号は内容の範囲の外にはみ出していることがあるので、外側に余裕を持たせる
    if zone == "top":
        return 0, max(0, y0 - int(h * 0.03)), w, min(h, y0 + band)
    return 0, max(0, y1 - band), w, min(h, y1 + int(h * 0.06))


def ocr_page_strip(ocr, pdf, p, zone):
    import numpy as np
    img = pdf[p - 1].render(scale=RENDER_SCALE).to_pil().convert("RGB")
    w, h = img.size
    box = strip_box(img, zone)
    bgr = np.asarray(img.crop(box))[:, :, ::-1].copy()
    try:
        num, cands = read_header_number(ocr, bgr, zone)
    except Exception as e:  # 1ページの失敗で全体を止めない
        num, cands = None, [{"error": str(e)}]
    return {"num": num, "cands": cands}


def run_ocr(pdf_path, pages, device, zone="top", ocr=None):
    ocr = ocr or make_ocr(device)
    pdf = pdfium.PdfDocument(str(pdf_path))
    readings = {}
    t0 = time.time()
    for k, p in enumerate(pages, 1):
        readings[p] = ocr_page_strip(ocr, pdf, p, zone)
        if k % 20 == 0 or k == len(pages):
            print(f"  OCR {k}/{len(pages)} ページ（{time.time() - t0:.0f} 秒）", flush=True)
    return readings


def cache_path(pdf_path, zone):
    """OCR 結果の保存先。上部（従来の既定）は従来の名前のまま。"""
    return OUT_DIR / f"{pdf_path.stem}_pagenumbers{'' if zone == 'top' else '_' + zone}.json"


def choose_zone(pdf_path, device, zone):
    """ページ番号が上部か下部かを、本の中ほどの 20 ページで両方試して決める。"""
    if zone != "auto":
        return zone
    pdf = pdfium.PdfDocument(str(pdf_path))
    n = len(pdf)
    sample = sorted({int(n * (0.2 + 0.6 * i / 19)) + 1 for i in range(20)})
    ocr = make_ocr(device)
    score = {z: sum(ocr_page_strip(ocr, pdf, p, z)["num"] is not None for p in sample) for z in ("top", "bottom")}
    chosen = "bottom" if score["bottom"] > score["top"] else "top"
    print(f"ページ番号の位置を判定: 上部 {score['top']}/{len(sample)} 件、下部 {score['bottom']}/{len(sample)} 件 → "
          f"{'上部（ヘッダー）' if chosen == 'top' else '下部（フッター）'}", flush=True)
    return chosen


# ---------- 解析 ----------
def compress(nums):
    """同じ偶奇の番号を 51, 53, 79〜83 のようにまとめる。"""
    nums = sorted(nums)
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] - nums[j] == 2:
            j += 1
        out.append(str(nums[i]) if i == j else f"{nums[i]}〜{nums[j]}（{j - i + 1}枚）")
        i = j + 1
    return "、".join(out) if out else "なし"


def detect_step(num_of):
    """隣り合う PDF ページの番号の差から、1 ページごとの番号の進み方（1 か 2）を決める。
    表面だけ・裏面だけを別々にスキャンした PDF は 2 ずつ（奇数ばかり／偶数ばかり）になる。"""
    ones = twos = 0
    for p, n in num_of.items():
        m = num_of.get(p + 1)
        if n is None or m is None:
            continue
        d = abs(m - n)
        ones += d == 1
        twos += d == 2
    return 2 if twos > ones else 1


def clean_readings(raw, step, total):
    """OCR の誤読・読めなかったページを、前後のページとの関係で補正する。

    前後 2 枚の番号が「PDF のページ数ぶんだけ step ずつ」一直線に並んでいれば、その間のページは抜けがなく、
    番号は必ず補間した値になる。間のページの読み取りがそれと違えば誤読、読めていなければ推定として補う。
    戻り値: (補正後の {PDFページ: 番号 or None}, メモ)"""
    num = dict(raw)
    trusted = {p for p, n in raw.items() if n is not None}
    notes = {"corrected": [], "filled": [], "dropped": []}
    for length in range(2, MAX_WINDOW + 1):
        for i in range(1, total - length + 1):
            j = i + length
            a, b = num.get(i), num.get(j)
            if a is None or b is None or i not in trusted or j not in trusted:
                continue
            for sgn in (1, -1):
                if b - a != sgn * step * length:
                    continue
                for k in range(i + 1, j):
                    e = a + sgn * step * (k - i)
                    if num.get(k) == e:
                        trusted.add(k)
                    elif k not in trusted or num.get(k) is None or length <= 3:
                        (notes["filled"] if num.get(k) is None else notes["corrected"]).append(
                            (k, num.get(k), e))
                        num[k] = e
                        trusted.add(k)
                break
    # 同じ番号が 2 か所に出たとき、前後と合わない（孤立した）方は読み間違いとして無視する
    where = {}
    for p, n in num.items():
        if n is not None:
            where.setdefault(n, []).append(p)
    for n, ps in where.items():
        if len(ps) < 2:
            continue
        def consistent(p):
            return any(num.get(q) is not None and abs(num[q] - n) in (1, step) for q in (p - 1, p + 1))
        ok = [p for p in ps if consistent(p)]
        if ok and len(ok) < len(ps):
            for p in ps:
                if p not in ok:
                    notes["dropped"].append((p, n))
                    num[p] = None
    return num, notes


def count_unread(num_of, start, step_dir):
    """start の次のページから step_dir（+1/-1）方向に、番号が読めないページが何枚続くか。"""
    c, p = 0, start + step_dir
    while p in num_of and num_of[p] is None:
        c += 1
        p += step_dir
    return c


def analyze(raw_num_of, total, first, last):
    """raw_num_of: {PDFページ番号: OCR で読めた番号 or None}。

    補正後の番号から「抜けた番号」を同じ進み方で連続する塊にまとめ、塊の前後の番号がある
    PDF ページの間（または端）にある、番号が印字されていないページの枚数を差し引く。"""
    step = detect_step(raw_num_of)
    num_of, notes = clean_readings(raw_num_of, step, total)
    where = {}                      # 番号 -> [PDFページ番号...]
    for p, n in num_of.items():
        if n is not None:
            where.setdefault(n, []).append(p)
    observed = set(where)
    unread = sorted(p for p, n in num_of.items() if n is None)
    if not observed:
        return None
    lo = first if first is not None else min(observed)
    hi = last if last is not None else max(observed)
    missing_nums = [n for n in range(lo, hi + 1) if n not in observed]

    groups = []                     # 同じ偶奇（step=2 のとき）ごとに、連続する番号の塊
    for cls in range(step):
        cur = []
        for n in (x for x in missing_nums if x % step == cls):
            if cur and n - cur[-1] == step:
                cur.append(n)
            else:
                if cur:
                    groups.append(cur)
                cur = [n]
        if cur:
            groups.append(cur)
    groups.sort(key=lambda g: g[0])

    gaps = []
    for g in groups:
        L, U = g[0] - step, g[-1] + step
        pl, pu = (where.get(L) or [None])[0], (where.get(U) or [None])[0]
        gap = {"nums": g, "L": L, "U": U, "pl": pl, "pu": pu, "unread_between": 0,
               "real": len(g), "certain": True, "where_text": None}
        near = pl is not None and pu is not None and abs(pu - pl) - 1 <= len(g) + 3
        if near:
            a, b = sorted((pl, pu))
            un = sum(1 for p in range(a + 1, b) if num_of.get(p, 0) is None)
            gap["unread_between"] = un
            gap["real"] = max(0, len(g) - un)
            gap["where_text"] = f"PDF {pl} ページ目（p.{L}）と {pu} ページ目（p.{U}）の間"
        else:
            # 前後の番号が離れている（別の束にまたがる）。どちらの番号の側に続くはずかを、
            # その番号が並びのどちら向きの途中にあるかで決める。
            cands = []
            if pu is not None:
                if num_of.get(pu - 1) == U + step:      # 降順で U に来ている → 小さい番号は U の次
                    cands.append(("after", pu, U, count_unread(num_of, pu, +1)))
                elif num_of.get(pu + 1) == U + step:    # 昇順の逆向き → U の前
                    cands.append(("before", pu, U, count_unread(num_of, pu, -1)))
            if pl is not None:
                if num_of.get(pl - 1) == L - step:      # 昇順で L に来ている → 大きい番号は L の次
                    cands.append(("after", pl, L, count_unread(num_of, pl, +1)))
                elif num_of.get(pl + 1) == L - step and num_of.get(pl - 1) != L - 1:
                    # 降順の途中（直前が L-1 なら、表面→裏面の折り返しで L が始まり）
                    cands.append(("before", pl, L, count_unread(num_of, pl, -1)))
            gap["certain"] = len(cands) == 1
            if cands:
                texts = [f"PDF {p} ページ目（p.{n}）の{'次' if d == 'after' else '前'}" for d, p, n, _ in cands]
                gap["where_text"] = " または ".join(texts)
                if len(cands) == 1:
                    # 束の端（末尾の裏表紙・奥付など）に番号なしのページがあっても、差し引かない
                    gap["unread_adjacent"] = cands[0][3]
            else:
                gap["where_text"] = "位置を特定できません"
                gap["certain"] = False
        gaps.append(gap)
    return {"lo": lo, "hi": hi, "step": step, "observed": observed, "where": where,
            "unread": unread, "gaps": gaps, "notes": notes, "total": total}


def build_report(pdf_path, res, first, last):
    gaps = res["gaps"]
    real_gaps = [g for g in gaps if g["real"] > 0]
    explained = [g for g in gaps if g["real"] == 0]
    total_real = sum(g["real"] for g in real_gaps)
    notes = res["notes"]
    L = []
    L.append(f"# 抜けページの検査結果: {pdf_path.name}\n")
    L.append(f"- PDF のページ数: {res['total']}")
    L.append(f"- 番号を特定できたページ: {len(res['observed'])} 種類 / 特定できなかったページ（番号の無い扉など）: {len(res['unread'])} 枚")
    L.append(f"- 調べた範囲: p.{res['lo']}〜p.{res['hi']}"
             + ("" if last is not None else "（最後の番号は読めた最大値。末尾の抜けは見つけられません。--last で指定できます）"))
    L.append(f"- 番号の進み方: PDF 1 ページにつき {res['step']} ずつ"
             + ("（表面・裏面を別々にスキャンした並び）" if res["step"] == 2 else ""))
    L.append("")
    L.append(f"## 抜けているページ: 約 {total_real} 枚\n")
    if not real_gaps:
        L.append("抜けは見つかりませんでした。\n")
    else:
        L.append("| 抜けた番号 | 入るはずだった位置 | 抜けた枚数 | 備考 |")
        L.append("|---|---|---|---|")
        for g in real_gaps:
            nums = f"p.{g['nums'][0]}〜p.{g['nums'][-1]}（{len(g['nums'])}枚。{res['step']}ずつ）" \
                if len(g["nums"]) > 3 else "、".join(f"p.{n}" for n in g["nums"])
            note = []
            if g["unread_between"]:
                note.append(f"番号なしのページ {g['unread_between']} 枚分は差し引き済み"
                            f"（どの番号が欠けたかは特定できません）")
            if g.get("unread_adjacent"):
                note.append(f"その直後に番号なしのページが {g['unread_adjacent']} 枚ある（扉・奥付など。差し引いていません）")
            if not g["certain"]:
                note.append("位置・枚数は目安")
            L.append(f"| {nums} | {g['where_text']} | {g['real']} | {'；'.join(note)} |")
        L.append("")
        L.append("抜けた番号の一覧（奇数）: " + compress([n for g in real_gaps for n in g["nums"] if n % 2]))
        L.append("抜けた番号の一覧（偶数）: " + compress([n for g in real_gaps for n in g["nums"] if n % 2 == 0]) + "\n")
    if explained:
        L.append("## 番号が印字されていないページとして説明がついた箇所（抜けではないと判断）\n")
        for g in explained:
            L.append(f"- {'、'.join('p.' + str(n) for n in g['nums'])}: {g['where_text']}"
                     f"（番号なしのページが {g['unread_between']} 枚）")
        L.append("")
    if notes["corrected"] or notes["filled"] or notes["dropped"]:
        L.append("## OCR の読み取りを前後の関係から補正した箇所\n")
        if notes["corrected"]:
            L.append("読み間違いを補正: " + "、".join(
                f"PDF {k} ページ目 {old}→{new}" for k, old, new in notes["corrected"]))
        if notes["filled"]:
            L.append("読めなかったが推定: " + "、".join(f"PDF {k} ページ目 = p.{e}" for k, _, e in notes["filled"]))
        if notes["dropped"]:
            L.append("前後と合わない読み取りを無視: " + "、".join(f"PDF {p} ページ目（{n}）" for p, n in notes["dropped"]))
        L.append("")
    L.append("## 注意\n")
    L.append("- 前付け（表紙・目次など）や章の扉は番号が印字されていないことがあり、先頭付近の「抜け」は誤報のことがあります。")
    L.append("- 番号の読み取りは OCR です。疑わしいときは `output\\<PDF名>_pagenumbers.json` の候補と、該当ページの実物を見比べてください。")
    return "\n".join(L) + "\n"


def parse_range(s, total):
    if not s:
        return list(range(1, total + 1))
    a, _, b = s.partition("-")
    a = int(a)
    b = int(b) if b else a
    return list(range(max(1, a), min(total, b) + 1))


def main():
    ap = argparse.ArgumentParser(description="スキャン PDF の抜けページ（印字ページ番号）を探す")
    ap.add_argument("pdf")
    ap.add_argument("--first", type=int, help="本の最初に調べるページ番号（既定: 読めた最小値）")
    ap.add_argument("--last", type=int, help="本の最後のページ番号（既定: 読めた最大値）")
    ap.add_argument("--pages", help="PDF の一部だけ処理（例 1-60）")
    ap.add_argument("--device", default="cuda", choices=["cuda", "cpu"])
    ap.add_argument("--zone", default="auto", choices=["auto", "top", "bottom"],
                    help="ページ番号の印字位置: top=ヘッダー / bottom=フッター / auto=自動判定（既定）")
    ap.add_argument("--redo", action="store_true", help="保存済みの OCR 結果を使わず読み直す")
    args = ap.parse_args()

    pdf_path = Path(args.pdf)
    total = len(pdfium.PdfDocument(str(pdf_path)))
    pages = parse_range(args.pages, total)
    OUT_DIR.mkdir(exist_ok=True)
    zone = choose_zone(pdf_path, args.device, args.zone)
    cache = cache_path(pdf_path, zone)

    readings = {}
    if cache.exists() and not args.redo:
        readings = {int(k): v for k, v in json.loads(cache.read_text(encoding="utf-8")).items()}
    todo = [p for p in pages if p not in readings]
    if todo:
        print(f"{pdf_path.name}: {total} ページ中 {len(todo)} ページを OCR します", flush=True)
        readings.update(run_ocr(pdf_path, todo, args.device, zone))
        cache.write_text(json.dumps(readings, ensure_ascii=False, indent=1), encoding="utf-8")
    else:
        print("保存済みの OCR 結果を使います（読み直すなら --redo）")

    raw = {p: readings[p]["num"] for p in pages}
    res = analyze(raw, total, args.first, args.last)
    if res is None:
        print("ページ番号を1つも読めませんでした。--pages で一部を試し、ヘッダーの位置を確認してください。")
        sys.exit(1)
    if len(res["unread"]) > len(pages) * 0.5:
        print(f"⚠ 半分以上（{len(res['unread'])}/{len(pages)} ページ）で番号が読めていません。結果は参考程度にしてください。")

    report = build_report(pdf_path, res, args.first, args.last)
    out_md = OUT_DIR / f"{pdf_path.stem}_missing_pages.md"
    out_md.write_text(report, encoding="utf-8")
    print("\n" + report)
    print(f"保存: {out_md}")


if __name__ == "__main__":
    main()
