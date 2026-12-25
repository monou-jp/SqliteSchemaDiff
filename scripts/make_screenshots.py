"""docs/img のスクリーンショットを作り直します（開発用）。

  python scripts/make_screenshots.py [--chrome CHROME のパス]

examples/make_sample.py で見本を作り、実際のコマンドの出力を端末風の画面にして、
ヘッドレスの Chrome（または Edge）で撮ります。日本語の等幅フォントに Google Fonts を使うため、
インターネットにつながっている必要があります。
"""
import argparse
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "sqlite_schema_diff.py"
OUT = ROOT / "docs" / "img"
WIDTH = 800                                                  # CSS の px。画像はこの2倍の幅になる

SHOTS = [
    # (画像の名前, 表示するコマンド, 実際の引数, 最大の行数)
    ("diff", "diff app.db schema.sql", ["diff", "app.db", "schema.sql"], None),
    ("test", "test app.db schema_risky.sql --rename 患者.氏名=名前 --show-values",
     ["test", "app.db", "schema_risky.sql", "--rename", "患者.氏名=名前", "--show-values"], None),
    ("apply", "apply app.db schema.sql --rename 患者.氏名=名前",
     ["apply", "app.db", "schema.sql", "--rename", "患者.氏名=名前"], None),          # 確認には yes と答える
    ("sql", "sql app.db schema.sql --rename 患者.氏名=名前",
     ["sql", "app.db", "schema.sql", "--rename", "患者.氏名=名前"], 34),
]
COLORS = {"31": "#ff8a80", "32": "#7ee2a8", "33": "#ffd166", "36": "#7cc8f0"}

PAGE = """<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=M+PLUS+1+Code:wght@400;700&display=block" rel="stylesheet">
<style>
html,body{margin:0;background:transparent}
.win{width:%(w)dpx;background:#16222c;border-radius:10px;overflow:hidden;font:15px/1.65 "M PLUS 1 Code","BIZ UDGothic","MS Gothic",monospace;color:#e8eef3}
.bar{height:34px;background:#22313d;display:flex;align-items:center;gap:8px;padding:0 14px;font:13px sans-serif;color:#9fb0bd}
.bar i{width:12px;height:12px;border-radius:50%%;background:#3a4b58;display:inline-block}.bar span{margin-left:10px}
pre{margin:0;padding:18px 22px 22px;white-space:pre-wrap;word-break:break-all;font:inherit}
.p{color:#7ee2a8}.c{font-weight:700;color:#fff}.more{color:#9fb0bd}
</style></head><body><div class="win"><div class="bar"><i></i><i></i><i></i><span>sqlite-schema-diff</span></div>
<pre><span class="p">$</span> <span class="c">python3 sqlite_schema_diff.py %(cmd)s</span>

%(body)s</pre></div>
<script>document.fonts.ready.then(function(){document.title=Math.ceil(document.querySelector('.win').getBoundingClientRect().height)})</script>
</body></html>"""


def find_chrome(given):
    cands = [given] if given else []
    cands += [shutil.which(n) for n in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge")]
    cands += [r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    for c in cands:
        if c and os.path.exists(c):
            return c
    sys.exit("Chrome が見つかりません。--chrome で場所を指定してください")


def ansi_to_html(s):
    out, color = [], None
    for part in re.split(r"(\x1b\[\d+m)", s):
        m = re.match(r"\x1b\[(\d+)m", part)
        if m:
            color = COLORS.get(m.group(1))
            continue
        t = html.escape(part)
        out.append('<span style="color:%s">%s</span>' % (color, t) if color and t else t)
    return "".join(out)


def run(args, cwd):
    env = dict(os.environ, FORCE_COLOR="1", PYTHONIOENCODING="utf-8")
    env.pop("NO_COLOR", None)
    r = subprocess.run([sys.executable, str(TOOL)] + args, cwd=str(cwd), env=env, input="yes\n".encode(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    text = r.stdout.decode("utf-8").replace("\r\n", "\n").replace(str(cwd) + os.sep, "")
    text = text.replace("yes と入力: ", "yes と入力: yes\n")    # 入力した文字は出力に残らないので足す
    text = re.sub(r"\d{8}-\d{6}", "20261225-101500", text)   # 控えの日時をそろえる
    return re.sub(r"(作成: sqlite-schema-diff \S+)\s+\S+ \S+", r"\1  2026-12-25 10:15", text)


def shoot(chrome, page, png, work):
    prof = work / "profile"
    common = [chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run", "--user-data-dir=" + str(prof),
              "--force-device-scale-factor=2", "--default-background-color=00000000", "--virtual-time-budget=8000"]
    dom = subprocess.run(common + ["--window-size=%d,2000" % WIDTH, "--dump-dom", page.as_uri()], stdout=subprocess.PIPE).stdout.decode("utf-8", "replace")
    m = re.search(r"<title>(\d+)</title>", dom)
    if not m:
        sys.exit("高さを測れませんでした: " + png.name)
    subprocess.run(common + ["--window-size=%d,%s" % (WIDTH, m.group(1)), "--screenshot=" + str(png), page.as_uri()],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)


SUMMARY = """<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8"><style>
html,body{margin:0;background:transparent}
.win{width:%(w)dpx;background:#fff;border:1px solid #d1d9e0;border-radius:10px;overflow:hidden;color:#1f2328;
font:14px/1.5 -apple-system,"Segoe UI","Noto Sans JP","Yu Gothic UI",Meiryo,sans-serif}
.bar{padding:12px 18px;border-bottom:1px solid #d1d9e0;background:#f6f8fa;font-weight:600}.bar span{color:#59636e;font-weight:400}
.md{padding:6px 22px 20px}h2{font-size:20px;padding-bottom:6px;border-bottom:1px solid #d1d9e0;margin:14px 0 12px}
table{border-collapse:collapse;width:100%%;margin:12px 0}th,td{border:1px solid #d1d9e0;padding:5px 10px;text-align:left}th{background:#f6f8fa}
tr:nth-child(2n) td{background:#f6f8fa}code{font:12px/1.4 Consolas,"Noto Sans JP",monospace;background:#eff2f5;padding:2px 5px;border-radius:5px}
.alert{border-left:4px solid #9a6700;padding:6px 14px;margin:14px 0}.alert b{color:#9a6700;display:block;margin-bottom:4px}
</style></head><body><div class="win"><div class="bar">test <span>のジョブの概要（GitHub Actions）</span></div><div class="md">%(body)s</div></div>
<script>document.fonts.ready.then(function(){document.title=Math.ceil(document.querySelector('.win').getBoundingClientRect().height)+2})</script>
</body></html>"""


def inline(s):
    """sqlite-schema-diff の出す Markdown（コードと \\| だけ）を HTML にする"""
    out = []
    for part in re.split(r"(``? .*? ``?|`[^`]*`)", s):
        if part.startswith("`"):
            out.append("<code>%s</code>" % html.escape(part.strip("`").strip().replace("\\|", "|")))
        else:
            out.append(html.escape(part.replace("\\|", "|")))
    return "".join(out)


def md_to_html(md):
    out, rows = [], []
    for line in md.split("\n") + [""]:
        if line.startswith("|"):
            if not line.startswith("|---"):
                rows.append([c.strip() for c in re.split(r"(?<!\\)\|", line)[1:-1]])
            continue
        if rows:
            out.append("<table><tr>%s</tr>%s</table>" % ("".join("<th>%s</th>" % inline(c) for c in rows[0]),
                       "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % inline(c) for c in r) for r in rows[1:])))
            rows = []
        if line.startswith("## "):
            out.append("<h2>%s</h2>" % inline(line[3:]))
        elif line == "> [!WARNING]":
            out.append('<div class="alert"><b>⚠ Warning</b>')
        elif line.startswith("> "):
            out.append(inline(line[2:]) + "</div>")
        elif line:
            out.append("<p>%s</p>" % inline(line))
    return "\n".join(out)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--chrome", help="Chrome か Edge の実行ファイル")
    a = p.parse_args()
    chrome = find_chrome(a.chrome)
    work = Path(tempfile.mkdtemp(prefix="shots-"))
    try:
        for name, shown, args, limit in SHOTS:
            sample = work / ("sample-" + name)
            subprocess.run([sys.executable, str(ROOT / "examples" / "make_sample.py"), str(sample)], check=True, stdout=subprocess.DEVNULL)
            text = run(args, sample).rstrip("\n")
            lines = text.split("\n")
            body = ansi_to_html("\n".join(lines[:limit]))
            if limit and len(lines) > limit:
                body += '\n<span class="more">…（以下 %d 行を省略）</span>' % (len(lines) - limit)
            page = work / (name + ".html")
            page.write_text(PAGE % {"w": WIDTH, "cmd": html.escape(shown), "body": body}, encoding="utf-8")
            shoot(chrome, page, OUT / (name + ".png"), work)
            print("作りました:", OUT / (name + ".png"))
        # --format markdown（GitHub Action）の表示例
        md = run(["diff", "app.db", "schema.sql", "--format", "markdown"], work / "sample-diff")
        page = work / "summary.html"
        page.write_text(SUMMARY % {"w": WIDTH, "body": md_to_html(md)}, encoding="utf-8")
        shoot(chrome, page, OUT / "summary.png", work)
        print("作りました:", OUT / "summary.png")
    finally:
        shutil.rmtree(str(work), ignore_errors=True)


if __name__ == "__main__":
    main()
