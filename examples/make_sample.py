"""試すための DB と、新しい構造を作ります。人の名前などは架空のものです。

  python3 examples/make_sample.py [作る場所（既定: sample）]

できるもの
  app.db             今の DB（患者 240 件、予約 860 件）
  schema.sql         新しい構造（列の改名・追加、必須への変更、表の追加など）
  schema_risky.sql   値が変わってしまう構造の例（診察券番号を数値の列にしている）
"""
import sqlite3
import sys
from pathlib import Path

d = Path(sys.argv[1] if len(sys.argv) > 1 else "sample")
if (d / "app.db").exists():
    sys.exit("すでにあります: %s（作り直すときは消してください）" % (d / "app.db"))
d.mkdir(parents=True, exist_ok=True)
con = sqlite3.connect(str(d / "app.db"))
con.executescript("""
CREATE TABLE 患者 (id INTEGER PRIMARY KEY AUTOINCREMENT, 氏名 TEXT NOT NULL, 電話 TEXT, 診察券番号 TEXT);
CREATE TABLE 予約 (id INTEGER PRIMARY KEY, 患者id INTEGER REFERENCES 患者(id), 日付 TEXT NOT NULL);
CREATE TABLE 作業用 (メモ TEXT);
CREATE INDEX idx_予約 ON 予約(日付);
""")
con.executemany("INSERT INTO 患者 (氏名, 電話, 診察券番号) VALUES (?, ?, ?)",
                [("見本 %d" % i, None if i % 40 == 0 else "", "%05d" % i) for i in range(1, 241)])
con.executemany("INSERT INTO 予約 (患者id, 日付) VALUES (?, ?)", [(i % 240 + 1, "2026-12-%02d" % (i % 28 + 1)) for i in range(860)])
con.commit()
con.close()

SCHEMA = """CREATE TABLE 患者 (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  名前 TEXT NOT NULL,                  -- 「氏名」から改名
  電話 TEXT NOT NULL DEFAULT '',       -- 必須に変更
  診察券番号 {card} UNIQUE,         -- 重複を禁止
  メール TEXT                          -- 追加
);
CREATE TABLE 予約 (id INTEGER PRIMARY KEY, 患者id INTEGER REFERENCES 患者(id), 日付 TEXT NOT NULL, 備考 TEXT);
CREATE TABLE 休診日 (日付 TEXT PRIMARY KEY, 理由 TEXT);
CREATE INDEX idx_予約 ON 予約(日付, 患者id);
"""
(d / "schema.sql").write_bytes(SCHEMA.format(card="TEXT   ").encode("utf-8"))
(d / "schema_risky.sql").write_bytes(SCHEMA.format(card="INTEGER").encode("utf-8"))
print("作りました: %s、%s、%s" % (d / "app.db", d / "schema.sql", d / "schema_risky.sql"))
