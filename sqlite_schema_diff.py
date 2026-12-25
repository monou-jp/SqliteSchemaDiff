#!/usr/bin/env python3
"""sqlite-schema-diff - SQLite の新旧の構造を比べ、データを残したまま新しい構造に直すツール

  python3 sqlite_schema_diff.py diff  今.db 新しい.db        違いを見る（何も変更しない）
  python3 sqlite_schema_diff.py sql   今.db 新しい.db -o migrate.sql   更新用の SQL を作る
  python3 sqlite_schema_diff.py test  今.db 新しい.db        写しで試し、データの変化を調べる
  python3 sqlite_schema_diff.py apply 今.db 新しい.db        控えを取って、今.db を更新する
  python3 sqlite_schema_diff.py dump  今.db -o schema.sql    構造だけを SQL に書き出す

「新しい.db」には、CREATE TABLE などを書いた .sql ファイルも使えます。
Python 3.6 以上。標準ライブラリだけで動きます。

BSD 3-Clause License  Copyright (c) 2026 門王 https://monou.jp
https://monou-jp.github.io/SqliteSchemaDiff/
"""
import argparse
import datetime as dt
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections import OrderedDict
from pathlib import Path
from urllib.parse import quote

__version__ = "1.1.0"
SQL_TIMEOUT = 60                                             # .sql を読むときの上限（秒）


class Fail(Exception):
    """利用者に伝えて止めるエラー"""


# ---------------------------------------------------------------- SQL を読む
TOKEN = re.compile(r"""
    (?P<c>--[^\n]*|/\*.*?(?:\*/|\Z)) | (?P<b>[xX]'[^']*') | (?P<s>'(?:[^']|'')*') |
    (?P<q>"(?:[^"]|"")*"|`(?:[^`]|``)*`|\[[^\]]*\]) | (?P<n>\.?\d(?:[eE][+-]\d|[\w.])*) |
    (?P<w>[^\W\d][\w$]*) | (?P<o>[^\s])
""", re.X | re.S)
ASCII = {i: i + 32 for i in range(65, 91)}


def low(s):
    """SQLite と同じく、英字だけ大文字と小文字を区別しない"""
    return s.translate(ASCII)


class Tok(object):
    __slots__ = ("k", "t", "a", "z")

    def __init__(self, k, t, a, z):
        self.k, self.t, self.a, self.z = k, t, a, z

    @property
    def name(self):
        if self.k != "q":
            return self.t[1:-1].replace("''", "'") if self.k == "s" else self.t
        c = self.t[-1]
        return self.t[1:-1] if c == "]" else self.t[1:-1].replace(c * 2, c)

    @property
    def kw(self):
        return low(self.t) if self.k == "w" else None

    @property
    def norm(self):
        return low(self.name) if self.k in "wq" else self.t if self.k == "s" else low(self.t)


def tokens(sql):
    return [Tok(m.lastgroup, m.group(), m.start(), m.end()) for m in TOKEN.finditer(sql) if m.lastgroup != "c"]


def norm(toks):
    return " ".join(t.norm for t in toks)


def q(name):
    return '"%s"' % name.replace('"', '""')


def lit(s):
    return "'%s'" % s.replace("'", "''")


def one(s):
    """1行のコメントや表示に使っても崩れない形にする"""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", s)


def close(toks, i):
    """toks[i] の「(」に対応する「)」の位置"""
    d = 0
    for j in range(i, len(toks)):
        if toks[j].k == "o":
            d += {"(": 1, ")": -1}.get(toks[j].t, 0)
            if not d:
                return j
    raise Fail("SQL の括弧が閉じていません")


START = {"constraint", "primary", "not", "null", "unique", "check", "default", "collate", "references", "generated", "as"}
LABEL = {"primary": "主キー", "not": "必須（NOT NULL）", "unique": "重複の禁止（UNIQUE）", "check": "値の制限（CHECK）",
         "default": "既定値", "collate": "照合順序（COLLATE）", "references": "外部キー", "as": "計算列"}


class Column(object):
    def __init__(self, toks, sql):
        self.name, self.key = toks[0].name, low(toks[0].name)
        self.end = toks[-1].z
        self.raw = " ".join(TOKEN.sub(lambda m: " " if m.lastgroup == "c" else m.group(), sql[toks[0].a:self.end]).split("\n")).strip()
        i = 1
        while i < len(toks) and toks[i].kw not in START:
            i = close(toks, i) + 1 if toks[i].t == "(" else i + 1
        self.type = sql[toks[1].a:toks[i - 1].z] if i > 1 else ""
        self.tnorm = norm(toks[1:i])
        self.parts, self.default = {}, None                 # 種類 → そろえた書き方
        while i < len(toks):
            kw, a = toks[i].kw, i
            if kw == "constraint":
                i += 2
                continue
            i += 1
            if kw == "default":
                i += toks[i].t in ("+", "-") and toks[i].k == "o"
                i = close(toks, i) + 1 if toks[i].t == "(" else i + 1
                v = toks[a + 1:i]
                x = v[0]
                if len(v) == 1 and (x.k == "q" or x.k == "w" and x.kw not in ("null", "true", "false", "current_time", "current_date", "current_timestamp")):
                    self.default = lit(x.name)               # DEFAULT "abc" は文字として扱われる
                elif len(v) == 1 and x.kw == "null":
                    continue
                else:
                    self.default = sql[x.a:v[-1].z]
                self.parts[kw] = self.default if len(v) == 1 else norm(v)
                continue
            if kw == "generated":
                while toks[i].kw != "as":
                    i += 1
                kw, a, i = "as", i, i + 1
            while i < len(toks):
                t = toks[i]
                if t.t == "(" and t.k == "o":
                    i = close(toks, i) + 1
                    continue
                if t.kw in START and not (kw == "references" and (toks[i - 1].kw == "set" or t.kw == "not" and i + 1 < len(toks) and toks[i + 1].kw == "deferrable")) \
                        and not (kw == "not" and i == a + 1):
                    break
                i += 1
            if kw != "null":
                v = norm(toks[a:i])
                self.parts[kw] = self.parts[kw] + " " + v if kw in self.parts else v
        if "not" in self.parts:
            self.parts["not"] = self.parts["not"].replace("not null", "", 1).strip() or "あり"

    @property
    def affinity(self):
        t = self.tnorm
        if "int" in t:
            return "INTEGER"
        if "char" in t or "clob" in t or "text" in t:
            return "TEXT"
        if "blob" in t or not t:
            return "BLOB"
        return "REAL" if "real" in t or "floa" in t or "doub" in t else "NUMERIC"


class Table(object):
    def __init__(self, name, sql):
        self.name, self.key, self.sql = name, low(name), sql
        toks = tokens(sql)
        self.virtual = toks[1].kw == "virtual"
        self.norm = norm(toks)
        self.cols, self.cons, self.opts = OrderedDict(), [], ""
        if self.virtual:
            return
        self.at = (toks[2].a, toks[2].z)                    # 名前の場所
        i, end = 4, close(toks, 3)
        self.opts = " ".join(sorted(x.strip() for x in norm(toks[end + 1:]).split(",") if x.strip()))
        while i < end:
            j = i
            while j < end and not (toks[j].t == "," and toks[j].k == "o"):
                j = close(toks, j) + 1 if toks[j].t == "(" and toks[j].k == "o" else j + 1
            part = toks[i:j]
            if part[0].kw in ("constraint", "primary", "unique", "check", "foreign"):
                self.cons.append(norm(part[2:] if part[0].kw == "constraint" else part))
            else:
                c = Column(part, sql)
                self.cols[c.key] = c
            i = j + 1
        self.rowid = "without rowid" not in self.opts
        self.strict = "strict" in self.opts
        self.pk = [c.key for c in self.cols.values() if "primary" in c.parts]
        for c in self.cons:
            if c.startswith("primary key"):
                self.pk = [t.name for t in tokens(c[c.index("("):]) if low(t.name) in self.cols]
        self.alias = None                                   # rowid そのものになる列（INTEGER PRIMARY KEY）
        if self.rowid and len(self.pk) == 1:
            c = self.cols[self.pk[0]]
            if c.tnorm == "integer" and "desc" not in c.parts.get("primary", "").split():
                self.alias = c.key
        self.auto = any("autoincrement" in c.parts.get("primary", "").split() for c in self.cols.values()) \
            or any(c.startswith("primary key") and "autoincrement" in c for c in self.cons)


class Obj(object):
    """索引・ビュー・トリガー"""
    def __init__(self, kind, name, table, sql):
        self.kind, self.name, self.key, self.table, self.sql = kind, name, low(name), low(table), sql
        self.toks = tokens(sql)
        self.norm = norm(self.toks)


KIND = OrderedDict([("index", "索引"), ("view", "ビュー"), ("trigger", "トリガー")])
SHADOW = ("content", "docsize", "config", "data", "idx", "segments", "segdir", "stat", "node", "parent", "rowid")


class Schema(object):
    def __init__(self, con):
        self.tables, self.objs = OrderedDict(), OrderedDict()
        self.version = con.execute("PRAGMA user_version").fetchone()[0]
        rows = con.execute("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY rowid").fetchall()
        self.raw = sorted(rows)
        virtual = [low(n) for k, n, _, s in rows if k == "table" and re.match(r"\s*CREATE\s+VIRTUAL", s, re.I)]
        shadow = {v + "_" + x for v in virtual for x in SHADOW}
        for kind, name, table, sql in rows:
            if low(name).startswith("sqlite_") or low(table) in shadow:
                continue
            if kind != "table":
                self.objs[kind, low(name)] = Obj(kind, name, table, sql)
                continue
            t = Table(name, sql)
            if not t.virtual:                                # 読み違えたまま進まないよう、SQLite の答えと照らし合わせる
                real = [low(r[1]) for r in con.execute("PRAGMA table_info(%s)" % q(name))]
                if real != [c.key for c in t.cols.values() if "as" not in c.parts]:
                    raise Fail("表「%s」の定義を読み取れませんでした。この表は手作業で直してください" % name)
            self.tables[t.key] = t


def uri(path):
    """SQLite に渡す file: の URI。Windows のネットワークの場所（\\\\server\\share）にも対応する"""
    p = os.path.abspath(str(path)).replace(os.sep, "/")
    return "file://" + ("" if p.startswith("/") else "/") + quote(p, safe="/:")


def connect(path, mode="ro"):
    return sqlite3.connect(uri(path) + "?mode=" + mode, uri=True, timeout=10, isolation_level=None)


def is_db(path):
    if os.path.isdir(str(path)):
        raise Fail("フォルダではなく、DB か .sql のファイルを指定してください: %s" % path)
    try:
        with open(str(path), "rb") as f:
            h = f.read(512)
    except IOError as e:
        raise Fail("開けません: %s（%s）" % (path, e.strerror))
    if not h or h.startswith(b"SQLite format 3\0"):
        return True
    if b"\0" in h:
        raise Fail("SQLite のファイルでも、SQL でもありません（暗号化された DB には対応していません）: %s" % path)
    return False


def load(path, need_db=False):
    if is_db(path):
        try:
            con = connect(path)
            try:
                return Schema(con)
            finally:
                con.close()
        except sqlite3.Error as e:
            raise Fail("DB を読めません: %s（%s）" % (path, e))
    if need_db:
        raise Fail("ここには SQLite の DB を指定してください: %s" % path)
    data = Path(path).read_bytes()
    try:
        sql = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        sql = data.decode("cp932", "replace")
    sql = re.sub(r"(?m)^\.[a-z].*$", "", sql)                # sqlite3 コマンド用の指示（.mode など）は読み飛ばす
    con = sqlite3.connect(":memory:", isolation_level=None)

    def guard(action, a, b, *_):                            # 構造を読むだけなので、ほかのファイルには触らせない
        if action in (24, 25) or action == 31 and low(b or "") == "load_extension":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    con.set_authorizer(guard)
    start = time.time()                                      # 終わらない SQL（再帰など）で止まったままにならないようにする
    con.set_progress_handler(lambda: time.time() - start > SQL_TIMEOUT, 10000)
    if hasattr(con, "setlimit"):                             # Python 3.11 以上: 大きすぎる値でメモリーを使い切らないようにする
        con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 100 * 1000 * 1000)
    try:
        con.executescript(sql)
        con.set_progress_handler(None, 0)
        con.set_authorizer(lambda *_: sqlite3.SQLITE_OK)
        return Schema(con)
    except sqlite3.Error as e:
        if time.time() - start > SQL_TIMEOUT:
            raise Fail("SQL を読めません: %s（%d 秒たっても終わりません。終わらない SELECT などがないか確かめてください）" % (path, SQL_TIMEOUT))
        raise Fail("SQL を読めません: %s（%s）" % (path, e))
    finally:
        con.close()


# ---------------------------------------------------------------- 比べる
class Item(object):
    """違い1つ。minor は、動作に影響しない違い"""
    def __init__(self, kind, change, name, table=None, old=None, new=None, minor=False, note=None):
        self.kind, self.change, self.name, self.table = kind, change, name, table
        self.old, self.new, self.minor, self.note = old, new, minor, note

    def json(self):
        return OrderedDict((k, getattr(self, k)) for k in ("kind", "change", "table", "name", "old", "new", "minor", "note") if getattr(self, k) is not None)


def show(c):
    return one(c.raw[len(c.raw) - len(c.raw.lstrip()):])


def compare_table(o, n, ren):
    """ren: {前の列: 新しい列}（どちらも小文字）"""
    out = []
    if o.virtual or n.virtual:
        if o.norm != n.norm:
            out.append(Item("virtual", "change", n.name, n.name, one(o.sql), one(n.sql)))
        return out
    back = {v: k for k, v in ren.items()}
    for c in n.cols.values():
        p = o.cols.get(back.get(c.key, c.key))
        if p is None or p.key in ren and ren[p.key] != c.key:
            out.append(Item("column", "add", c.name, n.name, None, show(c)))
            continue
        if p.name != c.name:
            out.append(Item("column", "rename", c.name, n.name, p.name, c.name, p.key == c.key))
        if p.tnorm != c.tnorm:
            pk = c.key in n.pk or p.key in o.pk
            same = p.affinity == c.affinity and not (n.strict or o.strict) and not (pk and "integer" in (p.tnorm, c.tnorm))
            out.append(Item("type", "change", c.name, n.name, p.type or "（なし）", c.type or "（なし）", same))
        for k in LABEL:
            a, b = p.parts.get(k), c.parts.get(k)
            if a != b:
                out.append(Item(k, "change", c.name, n.name, a or "なし", b or "なし"))
    for p in o.cols.values():
        if p.key not in ren and p.key not in n.cols:
            out.append(Item("column", "remove", p.name, n.name, show(p), None))
    a, b = list(o.cons), list(n.cons)
    for x in o.cons:
        if x in b:
            a.remove(x)
            b.remove(x)
    out += [Item("constraint", "remove", x, n.name, x, None) for x in a] + [Item("constraint", "add", x, n.name, None, x) for x in b]
    if o.opts != n.opts:
        out.append(Item("option", "change", n.name, n.name, o.opts or "なし", n.opts or "なし"))
    if not any(not i.minor for i in out):
        x, y = [ren.get(k, k) for k in o.cols], list(n.cols)
        if x != y:
            out.append(Item("order", "change", n.name, n.name, ", ".join(x), ", ".join(y), True))
    return out


def compare(old, new, ren_t=None, ren_c=None):
    ren_t, ren_c, out = ren_t or {}, ren_c or {}, []
    back = {v: k for k, v in ren_t.items()}
    for t in new.tables.values():
        o = old.tables.get(back.get(t.key, t.key))
        if o is None or o.key in ren_t and ren_t[o.key] != t.key:
            out.append(Item("table", "add", t.name, None, None, "%d 列" % len(t.cols) if t.cols else "仮想表"))
            continue
        if o.key != t.key:
            out.append(Item("table", "rename", t.name, None, o.name, t.name))
        out += compare_table(o, t, ren_c.get(t.key, {}))
    for o in old.tables.values():
        if o.key not in new.tables and o.key not in ren_t:
            out.append(Item("table", "remove", o.name, None, "%d 列" % len(o.cols) if o.cols else "仮想表", None))
    for k, n in new.objs.items():
        o = old.objs.get(k)
        if o is None:
            out.append(Item(n.kind, "add", n.name, None, None, one(n.sql)))
        elif o.norm != n.norm:
            out.append(Item(n.kind, "change", n.name, None, one(o.sql), one(n.sql)))
    for k, o in old.objs.items():
        if k not in new.objs:
            out.append(Item(o.kind, "remove", o.name, None, one(o.sql), None))
    if new.version and old.version != new.version:
        out.append(Item("user_version", "change", "user_version", None, str(old.version), str(new.version)))
    return out


def rename_hints(old, new, items, ren_t):
    back, out = {v: k for k, v in ren_t.items()}, []
    for t in new.tables.values():
        o = old.tables.get(back.get(t.key, t.key))
        if o is None:
            continue
        gone = [o.cols[low(i.name)] for i in items if i.kind == "column" and i.change == "remove" and i.table == t.name]
        came = [t.cols[low(i.name)] for i in items if i.kind == "column" and i.change == "add" and i.table == t.name]
        for a in gone:
            hit = [b for b in came if b.affinity == a.affinity and b.parts == a.parts]
            if len(hit) == 1 and sum(x.affinity == a.affinity and x.parts == a.parts for x in gone) == 1:
                out.append((t.name, a.name, hit[0].name))
    gone = [old.tables[low(i.name)] for i in items if i.kind == "table" and i.change == "remove"]
    came = [new.tables[low(i.name)] for i in items if i.kind == "table" and i.change == "add"]
    for a in gone:
        hit = [b for b in came if a.cols and list(a.cols) == list(b.cols)]
        if len(hit) == 1:
            out.append((None, a.name, hit[0].name))
    return out


# ---------------------------------------------------------------- 更新の手順を作る
class Plan(object):
    def __init__(self, old, new, opt):
        self.old, self.new, self.opt = old, new, opt
        self.ren_t, self.ren_c, self.fill = self.options()
        self.items = compare(old, new, self.ren_t, self.ren_c)
        self.hints = rename_hints(old, new, self.items, self.ren_t)
        self.steps, self.warn, self.stop, self.kept = [], [], [], []
        self.maps, self.rebuilt, self.how = OrderedDict(), {}, OrderedDict()
        self.build()

    # --- --rename などの指定を読む
    def options(self):
        ren_t, ren_c, fill = {}, {}, {}
        for x in self.opt.rename_table:
            a, s, b = x.partition("=")
            if not s or low(a) not in self.old.tables or low(b) not in self.new.tables:
                raise Fail("--rename-table は「前の表=新しい表」で、両方にある名前を指定してください: %s" % x)
            if low(a) in self.new.tables or low(b) in self.old.tables:
                raise Fail("--rename-table: 改名の前後の名前が、新旧の両方にあります: %s" % x)
            ren_t[low(a)] = low(b)
        back = {v: k for k, v in ren_t.items()}

        def col(x, flag, exact):
            """「表.列=値」を分ける。表は新しいほうの名前"""
            a, s, v = x.partition("=")
            t, d, c = a.partition(".")
            if not s or not d or low(t) not in self.new.tables:
                raise Fail("%s は「表.列=%s」で指定してください（表は新しいほうの名前）: %s" % (flag, exact, x))
            return low(t), low(c), v
        for x in self.opt.rename:
            t, a, b = col(x, "--rename", "新しい列")
            o = self.old.tables.get(back.get(t, t))
            if o is None or a not in o.cols or low(b) not in self.new.tables[t].cols:
                raise Fail("--rename: 前の列か新しい列が見つかりません: %s" % x)
            if low(b) in o.cols or a in self.new.tables[t].cols:
                raise Fail("--rename: 改名の前後の列が、新旧の両方にあります: %s" % x)
            if low(b) in ren_c.get(t, {}).values():
                raise Fail("--rename: 2つの列を同じ名前にはできません: %s" % x)
            ren_c.setdefault(t, {})[a] = low(b)
        for flag, xs in (("--fill", self.opt.fill), ("--fill-sql", self.opt.fill_sql)):
            for x in xs:
                t, c, v = col(x, flag, "値")
                n = self.new.tables[t].cols.get(c)
                if n is None or "as" in n.parts:
                    raise Fail("%s: 新しい表に、値を入れられる列「%s」がありません" % (flag, c))
                if flag == "--fill":
                    v = v if n.affinity != "TEXT" and re.match(r"^-?\d+(\.\d+)?$", v) else lit(v)
                fill[t, c] = v
        return ren_t, ren_c, fill

    def add(self, sql, note=None):
        self.steps.append((sql.strip().rstrip(";"), note))

    def build(self):
        old, new, drop = self.old, self.new, self.opt.drop
        back = {v: k for k, v in self.ren_t.items()}
        exact = self.opt.exact
        plan = []                                            # (方法, 前の表, 新しい表, 違い)
        for t in new.tables.values():
            o = old.tables.get(back.get(t.key, t.key))
            if o is None:
                plan.append(("create", None, t, []))
                continue
            its = [i for i in self.items if i.table == t.name and i.kind not in KIND]
            act = [i for i in its if not i.minor or exact]
            if t.virtual or o.virtual:
                if act:
                    self.stop.append("仮想表「%s」（全文検索など）の変更は、自動ではできません。手作業で作り直してください" % t.name)
                continue
            self.maps[t.key] = (o, t)
            gone = [i for i in act if i.kind == "column" and i.change == "remove"]
            if not drop:
                for i in gone:
                    self.kept.append("列 %s.%s" % (t.name, i.name))
                    c = o.cols[low(i.name)]
                    if "not" in c.parts and c.default is None and c.key != o.alias:
                        self.warn.append("残す列「%s.%s」は必須（NOT NULL）で既定値がありません。新しいプログラムからの登録が失敗するおそれがあります" % (t.name, i.name))
                act = [i for i in act if i not in gone]
            if o.key != t.key or act:
                adds = [t.cols[low(i.name)] for i in act if i.kind == "column" and i.change == "add"]
                easy = o.key == t.key and len(adds) == len(act) and all(self.can_add(t, c) for c in adds)
                plan.append(("alter" if easy else "rebuild", o, t, adds))
        redo = {o.key for how, o, _, _ in plan if how == "rebuild"}
        dead = [] if not drop else [t for t in old.tables.values() if t.key not in new.tables and t.key not in self.ren_t]
        if not drop:
            self.kept += ["表 " + t.name for t in old.tables.values() if t.key not in new.tables and t.key not in self.ren_t]
        lost = redo | {t.key for t in dead}                  # いったん消える表。付いている索引も一緒に消える
        reset = bool(lost)                                   # ビューとトリガーは、表の入れ替えの前に外して後で戻す
        first, last = [], []
        for key, o in old.objs.items():
            n = new.objs.get(key)
            same = n is not None and n.norm == o.norm
            gone = o.table in lost if o.kind == "index" else reset
            if n is None and not drop:
                why = self.cannot_keep(o) if gone else None
                if why:
                    self.warn.append("%s「%s」は、%sため戻せません（元の定義は控えに残ります）" % (KIND[o.kind], o.name, why))
                    self.kept = [k for k in self.kept if k != KIND[o.kind] + " " + o.name]
                else:
                    self.kept.append(KIND[o.kind] + " " + o.name)
                    if gone:
                        last.append((o, None))
            if o.kind == "index" and gone:
                continue                                     # 表と一緒に消える
            if gone or n is None and drop or n is not None and not same:
                first.append(o)
        for key, n in new.objs.items():
            o = old.objs.get(key)
            if o is None or o.norm != n.norm or (o.table in lost if o.kind == "index" else reset):
                last.append((n, None))
        rank = {"trigger": 0, "view": 1, "index": 2}
        for o in sorted(first, key=lambda o: rank[o.kind]):
            self.add("DROP %s %s" % (o.kind.upper(), q(o.name)), "%s「%s」を外す" % (KIND[o.kind], one(o.name)))
        for t in dead:
            self.add("DROP TABLE %s" % q(t.name), "表「%s」を削除" % one(t.name))
            self.how[t.name] = "削除"
        for how, o, t, adds in plan:
            if how == "create":
                self.add(t.sql, "表「%s」を追加" % one(t.name))
                self.how[t.name] = "追加"
            elif how == "alter":
                for c in adds:
                    self.add("ALTER TABLE %s ADD COLUMN %s" % (q(t.name), c.raw), "「%s」に列「%s」を追加" % (one(t.name), one(c.name)))
                self.how[t.name] = "列の追加だけ"
            else:
                self.rebuild(o, t)
                self.how[t.name] = "表を作り直して、データを移す"
        for o, _ in sorted(last, key=lambda x: -rank[x[0].kind]):
            self.add(o.sql, "%s「%s」を作る" % (KIND[o.kind], one(o.name)))
        v = self.opt.user_version if self.opt.user_version is not None else new.version
        if v and v != old.version:
            self.add("PRAGMA user_version = %d" % v, "版の番号")
        self.version = v or old.version
        for (t, c) in self.fill:
            if t not in self.rebuilt:
                raise Fail("--fill の「%s.%s」は、値を埋める必要がありません（追加・変更する列に指定してください）" % (new.tables[t].name, new.tables[t].cols[c].name))

    def can_add(self, t, c):
        """ALTER TABLE ... ADD COLUMN で足せるか"""
        if (t.key, c.key) in self.fill or set(c.parts) & {"primary", "unique", "check", "as"}:
            return False
        d = c.default
        if d is not None and (d.lstrip().startswith("(") or low(d).startswith("current_")):
            return False
        if "not" in c.parts and d is None:
            return False
        return not ("references" in c.parts and d is not None)

    def cannot_keep(self, o):
        """表を作り直したあと、前にだけあった索引などを戻せない理由"""
        t = self.new.tables.get(o.table)
        if o.kind != "view" and t is None and ("view", o.table) not in self.new.objs:
            if o.table in self.ren_t:
                return "表の名前が変わった"
            return None if o.table in self.old.tables else "対象がなくなった"
        names = {x.norm for x in o.toks if x.k in "wq"}
        for k in self.ren_t:
            if k in names:
                return "表の名前が変わった"
        for t, m in self.ren_c.items():
            if (o.table == t or t in names) and names & set(m):
                return "使っている列の名前が変わった"
        return None

    def rebuild(self, o, t):
        names = set(self.old.tables) | set(self.new.tables) | {k[1] for k in self.old.objs} | {k[1] for k in self.new.objs}
        tmp = "_new_" + t.name
        while low(tmp) in names:
            tmp = "_" + tmp
        ren = self.ren_c.get(t.key, {})
        back = {v: k for k, v in ren.items()}
        keep = [c for c in o.cols.values() if c.key not in ren and c.key not in t.cols] if not self.opt.drop else []
        sql, end = t.sql, max(c.end for c in t.cols.values())
        for c in keep:
            if "primary" in c.parts or c.key in o.pk:
                self.stop.append("主キーの列「%s.%s」がなくなります。消してよければ --drop、改名なら --rename を付けてください" % (t.name, c.name))
        extra = "".join(",\n  " + c.raw for c in keep)
        sql = sql[:t.at[0]] + q(tmp) + sql[t.at[1]:end] + extra + sql[end:]
        dst, src, notes = [], [], []
        for c in t.cols.values():
            if "as" in c.parts:
                continue
            p, f = o.cols.get(back.get(c.key, c.key)), self.fill.get((t.key, c.key))
            must = "not" in c.parts and c.key != t.alias or t.strict and c.key in t.pk or not t.rowid and c.key in t.pk
            if p is None:
                if f is None:
                    if must and c.default is None:
                        self.stop.append("新しい必須の列「%s.%s」に入れる値が決まっていません。--fill %s.%s=値 を付けてください" % (t.name, c.name, t.name, c.name))
                    continue
                dst.append(q(c.name))
                src.append(f)
                continue
            e = q(p.name)
            if must and not ("not" in p.parts or p.key == o.alias):
                f = f if f is not None else c.default
                if f is not None:
                    e = "COALESCE(%s, %s)" % (e, f)
                    notes.append("空（NULL）の「%s」には %s を入れる" % (one(c.name), one(f)))
            elif f is not None:
                e = "COALESCE(%s, %s)" % (e, f)
            dst.append(q(c.name))
            src.append(e)
        for c in keep:
            if "as" not in c.parts:
                dst.append(q(c.name))
                src.append(q(c.name))
        order = None                                         # 移す前後で、行を突き合わせるための並び順
        if o.rowid and t.rowid:
            rid = [r for r in ("rowid", "_rowid_", "oid") if r not in o.cols and r not in t.cols]
            if not o.alias and not t.alias and rid:
                dst.insert(0, rid[0])
                src.insert(0, rid[0])
                order = ([rid[0]], [rid[0]])
            elif o.alias and t.alias and ren.get(o.alias, o.alias) == t.alias:
                order = ([q(o.alias)], [q(t.alias)])
        elif o.pk and all(ren.get(k, k) in t.cols and t.cols[ren.get(k, k)].affinity == o.cols[k].affinity for k in o.pk):
            order = ([q(k) for k in o.pk], [q(ren.get(k, k)) for k in o.pk])
        self.rebuilt[t.key] = order
        head = "表「%s」を作り直す" % one(t.name) + "".join("\n-- " + n for n in notes)
        self.add(sql, head)
        if dst:
            self.add("INSERT INTO %s (%s)\n  SELECT %s\n  FROM %s" % (q(tmp), ", ".join(dst), ", ".join(src), q(o.name)))
        if o.auto and t.auto:                                # 消した行の番号が、また使われないようにする
            self.add("DELETE FROM sqlite_sequence WHERE name = %s" % lit(tmp))
            self.add("INSERT INTO sqlite_sequence (name, seq) SELECT %s, seq FROM sqlite_sequence WHERE name = %s" % (lit(tmp), lit(o.name)))
        self.add("DROP TABLE %s" % q(o.name))
        self.add("ALTER TABLE %s RENAME TO %s" % (q(tmp), q(t.name)))

    def script(self, bail=True):
        head = ["-- SQLite の構造の更新  作成: sqlite-schema-diff %s  %s" % (__version__, dt.datetime.now().strftime("%Y-%m-%d %H:%M")),
                "-- 実行の前に、必ず DB の控えを取ってください。"]
        if bail:
            head += ["-- 実行: sqlite3 app.db < このファイル", "", "-- 失敗したら、そこで止める（この行を消すと、失敗しても先へ進み、データを失うことがあります）", ".bail on"]
        else:
            head += ["-- 途中で失敗したら、必ず止めて ROLLBACK してください。続けて実行すると、データを失うことがあります。"]
        body = ["", "PRAGMA foreign_keys = OFF;", "BEGIN IMMEDIATE;"]
        for sql, note in self.steps:
            body += (["", "-- " + note] if note else []) + [sql + ";"]
        return "\n".join(head + body + ["", "PRAGMA foreign_key_check;  -- 何か表示されたら、外部キーの相手がない行があります", "COMMIT;", ""])


# ---------------------------------------------------------------- 実行と確認
def copy_db(src, dst, wal_ok=False):
    """使用中でも整合した写しを作る"""
    con = connect(src)
    try:
        if hasattr(con, "backup"):
            out = sqlite3.connect(str(dst))
            try:
                con.backup(out)
                if out.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal":
                    out.execute("PRAGMA journal_mode = DELETE")
            finally:
                out.close()
            return
        # Python 3.6 には backup がない。読み取りのロックを持ったまま、別のプロセスで写す
        if con.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal":
            raise Fail("Python 3.6 では、WAL を使う DB の写しを安全に作れません。Python 3.7 以上で実行してください")
        con.execute("BEGIN")
        con.execute("SELECT count(*) FROM sqlite_master").fetchone()
        subprocess.check_call([sys.executable, "-c", "import shutil,sys;shutil.copyfile(sys.argv[1],sys.argv[2])", str(src), str(dst)])
    finally:
        con.close()


def count(con, name):
    return con.execute("SELECT count(*) FROM %s" % q(name)).fetchone()[0]


def orphans(con):
    """外部キーの相手がない行。{(表, 相手): 件数}"""
    out = {}
    try:
        for r in con.execute("PRAGMA foreign_key_check"):
            out[r[0], r[2]] = out.get((r[0], r[2]), 0) + 1
    except sqlite3.Error as e:
        out["定義", str(e)] = 1
    return out


def execute(con, plan):
    label = ""
    for sql, note in plan.steps:
        label = note.split("\n")[0] if note else label
        try:
            con.execute(sql)
        except sqlite3.Error as e:
            msg = str(e)
            tip = ""
            m = re.match(r"(UNIQUE|NOT NULL|CHECK) constraint failed: (.*)", msg)
            if m:
                w = m.group(2).replace("_new_", "")
                tip = {"UNIQUE": "\n    重複している値があります: %s。先に重複を直してください" % w,
                       "NOT NULL": "\n    空（NULL）の行があります: %s。--fill %s=値 で埋める値を決めてください" % (w, w),
                       "CHECK": "\n    新しい値の制限に合わない行があります: %s" % w}[m.group(1)]
            raise Fail("「%s」で失敗しました: %s%s" % (label, msg, tip))


def verify(con, plan, before, fk):
    """更新のあとの構造・件数・外部キーを確かめる。問題の一覧を返す"""
    bad = []
    now = Schema(con)
    for i in compare(now, plan.new):
        if not i.minor and i.kind != "user_version" and (i.change != "remove" or plan.opt.drop):
            bad.append("構造が新しい定義と合いません: %s %s" % (i.table or "", i.name))
    if now.version != plan.version:
        bad.append("user_version が合いません")
    for t, n in before.items():
        name = plan.new.tables[t].name
        m = count(con, name)
        if m != n:
            bad.append("「%s」の件数が変わりました: %d → %d" % (name, n, m))
    for k, n in orphans(con).items():
        if n > fk.get(k, 0):
            bad.append("外部キーの相手がない行があります: %s → %s（%d 件）" % (k[0], k[1], n - fk.get(k, 0)) if k[0] != "定義" else "外部キーの定義に問題があります: " + k[1])
    return bad


def before_counts(con, plan):
    return OrderedDict((k, count(con, o.name)) for k, (o, _) in plan.maps.items())


def text(v):
    return v if isinstance(v, bytes) else b"" if v is None else str(v).encode()


def changed_values(a, b, plan, key):
    """作り直した表の値を、1行ずつ比べる。列ごとの {種類: 件数, 例}"""
    o, t = plan.maps[key]
    order, ren = plan.rebuilt[key], plan.ren_c.get(key, {})
    if order is None:
        return None
    pairs = [(c.name, t.cols[ren.get(c.key, c.key)].name) for c in o.cols.values()
             if ren.get(c.key, c.key) in t.cols and "as" not in t.cols[ren.get(c.key, c.key)].parts]
    if not pairs:
        return []
    for c in (a, b):
        c.text_factory = bytes
    try:
        x = a.execute("SELECT %s FROM %s ORDER BY %s" % (", ".join(q(p[0]) for p in pairs), q(o.name), ", ".join(order[0])))
        y = b.execute("SELECT %s FROM %s ORDER BY %s" % (", ".join(q(p[1]) for p in pairs), q(t.name), ", ".join(order[1])))
        res = [[p[1], 0, 0, []] for p in pairs]             # 名前, 埋めた件数, 変わった件数, 例
        for r, s in zip(x, y):
            if r == s:
                continue
            for i, (u, v) in enumerate(zip(r, s)):
                if u == v or text(u) == text(v) and u is not None:
                    continue
                res[i][1 if u is None else 2] += 1
                if u is not None and len(res[i][3]) < 3:
                    res[i][3].append((text(u).decode("utf-8", "replace")[:30], text(v).decode("utf-8", "replace")[:30]))
    finally:
        for c in (a, b):
            c.text_factory = str
    return [r for r in res if r[1] or r[2]]


def rehearse(path, plan, out):
    """写しで更新を試し、結果を表示する。成功なら True"""
    d = tempfile.mkdtemp(prefix="sqlite-schema-diff-")               # 本人だけが読めるフォルダ
    try:
        old, new = os.path.join(d, "old.db"), os.path.join(d, "new.db")
        copy_db(path, old)
        shutil.copyfile(old, new)
        a, b = connect(old), connect(new, "rw")
        try:
            r = a.execute("PRAGMA quick_check").fetchone()[0]
            if r != "ok":
                raise Fail("DB が壊れています。先に控えから戻すなどしてください: %s" % one(r))
            before, fk = before_counts(a, plan), orphans(a)
            b.execute("PRAGMA foreign_keys = OFF")
            b.execute("BEGIN IMMEDIATE")
            execute(b, plan)
            bad = verify(b, plan, before, fk)
            b.execute("COMMIT")
            r = b.execute("PRAGMA integrity_check").fetchone()[0]
            if r != "ok":
                bad.append("更新後の DB の検査で問題が見つかりました: " + one(r))
            loss = False
            for k, n in before.items():
                t, res = plan.maps[k][1], []
                if k in plan.rebuilt:
                    res = changed_values(a, b, plan, k)
                    if res is None:
                        out("[情報] %s: 行の番号が変わるため、件数だけを確かめました" % one(t.name))
                        res = []
                if k in plan.rebuilt or t.name in plan.how:
                    out("[ OK ] %s: %d 件" % (one(t.name), n) if not any(x[2] for x in res) else "[注意] %s: %d 件" % (one(t.name), n))
                for name, filled, diff, ex in res:
                    if filled:
                        out("         %s: 空の %d 件に値を入れます" % (one(name), filled))
                    if diff:
                        loss = True
                        out("         %s: %d 件の値が変わります%s" % (one(name), diff, "（例: %s）" % "、".join("%r → %r" % e for e in ex) if plan.opt.show_values else "（--show-values で例を表示）"))
            for v in plan.new.objs.values():
                if v.kind == "view":
                    try:
                        b.execute("SELECT * FROM %s LIMIT 0" % q(v.name))
                    except sqlite3.Error as e:
                        bad.append("ビュー「%s」が開けません: %s" % (v.name, e))
            for x in bad:
                out("[ NG ] " + one(x))
            return not bad, loss
        finally:
            a.close()
            b.close()
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- 表示
COLOR = {"[ OK ]": "32", "[ NG ]": "31", "[注意]": "33", "[情報]": "36", "[追加]": "32", "[削除]": "31", "[変更]": "33", "[残す]": "36"}


def width(s):
    return sum(2 if unicodedata.east_asian_width(c) in "WFA" else 1 for c in s)


def pad(s, n):
    return s + " " * max(1, n - width(s))


def printer(a):
    color = not a.no_color and not os.environ.get("NO_COLOR") and (bool(os.environ.get("FORCE_COLOR")) or sys.stdout.isatty())

    def out(s="", c=None):
        if color:
            m = re.match(r"\s*(\[(?:.{1,4})\])", s)
            if c:
                s = "\x1b[%sm%s\x1b[0m" % (c, s)
            elif m and m.group(1) in COLOR:
                s = s.replace(m.group(1), "\x1b[%sm%s\x1b[0m" % (COLOR[m.group(1)], m.group(1)), 1)
        print(s)
    return out


def print_diff(items, hints, out, every=False):
    seen = OrderedDict()
    for i in items:
        if i.table:
            seen.setdefault(i.table, []).append(i)
    minor = 0
    for i in items:
        if i.kind == "table" and i.change == "add":
            out("[追加] 表 %s（%s）" % (one(i.name), i.new))
        elif i.kind == "table" and i.change == "remove":
            out("[削除] 表 %s（%s）" % (one(i.name), i.old))
        elif i.kind == "table":
            out("[変更] 表 %s → %s（改名）" % (one(i.old), one(i.new)))
    for t, its in seen.items():
        real = [i for i in its if not i.minor or every]
        minor += len(its) - len([i for i in its if not i.minor])
        if not real:
            continue
        out("[変更] 表 " + one(t))
        w = min(24, max(width(i.name) for i in real if i.kind not in ("constraint", "option", "order", "virtual")) + 2) if any(i.kind not in ("constraint", "option", "order", "virtual") for i in real) else 2
        for i in real:
            m = "（動作は同じ）" if i.minor else ""
            if i.kind == "column" and i.change == "add":
                out("         + 列を追加  %s" % i.new, "32")
            elif i.kind == "column" and i.change == "remove":
                out("         - 列を削除  %s" % i.old, "31")
            elif i.kind == "column":
                out("         ~ 列を改名  %s → %s%s" % (one(i.old), one(i.new), m))
            elif i.kind == "constraint":
                out("         %s 表の制約  %s" % ("+" if i.change == "add" else "-", one(i.name)), "32" if i.change == "add" else "31")
            elif i.kind == "order":
                out("         ~ 列の並び順（動作は同じ）")
            elif i.kind in ("option", "virtual"):
                out("         ~ 表の設定  %s → %s" % (i.old, i.new))
            else:
                out("         ~ %s%s  %s → %s%s" % (pad(one(i.name), w), "型" if i.kind == "type" else LABEL[i.kind], one(i.old), one(i.new), m))
    for i in items:
        if i.kind in KIND:
            out("[%s] %s %s" % ({"add": "追加", "remove": "削除", "change": "変更"}[i.change], KIND[i.kind], one(i.name)))
        elif i.kind == "user_version":
            out("[変更] user_version  %s → %s" % (i.old, i.new))
    for t, a, b in hints:
        out("[注意] 「%s」と「%s」は、改名かもしれません。改名なら次を付けてください（付けないと、データは移りません）" % (one(a), one(b)))
        out("         --rename %s.%s=%s" % (one(t), one(a), one(b)) if t else "         --rename-table %s=%s" % (one(a), one(b)))
    if minor and not every:
        out("[情報] 書き方や並び順だけの違いが %d 件あります（動作は同じ。--exact で表示）" % minor)


def code(s):
    """Markdown の表の中で、そのまま見せる"""
    s = one(s).replace("|", "\\|")
    fence = "`" * (max([len(x) for x in re.findall(r"`+", s)] or [0]) + 1)
    return "%s %s %s" % (fence, s, fence) if "`" in s else "`%s`" % s


def markdown(items, hints, old, new, every=False):
    """違いを Markdown にする（GitHub の PR やジョブの概要に貼る用）"""
    real = [i for i in items if not i.minor or every]
    word = {"add": "追加", "remove": "削除", "change": "変更", "rename": "改名"}
    lines = ["## sqlite-schema-diff", "", "%s → %s" % (code(str(old)), code(str(new))), ""]
    if not real:
        lines.append("構造は同じです。")
    else:
        lines += ["違いが %d 件あります。" % len([i for i in items if not i.minor]), "", "| 変更 | 対象 | 内容 |", "|---|---|---|"]
        for i in real:
            what = word[i.change] + ("（動作は同じ）" if i.minor else "")
            where = code("%s.%s" % (i.table, i.name)) if i.table and i.kind not in ("constraint", "option", "order", "virtual") else code(i.table or i.name)
            if i.kind == "table":
                row = ("表", code(i.old) + " → " + code(i.new) if i.change == "rename" else (i.new or i.old))
            elif i.kind == "column":
                row = ("列", code(i.old) + " → " + code(i.new) if i.change == "rename" else code(i.new or i.old))
            elif i.kind in ("constraint", "option", "order", "virtual"):
                label = {"constraint": "表の制約", "option": "表の設定", "order": "列の並び順", "virtual": "仮想表"}[i.kind]
                row = (label, code(i.new or i.old) if i.kind == "constraint" else code(i.old) + " → " + code(i.new))
            elif i.kind in KIND or i.kind == "user_version":
                row = (KIND.get(i.kind, "user_version"), code(i.old) + " → " + code(i.new) if i.change == "change" else code(i.new or i.old))
            else:
                row = ("列", "%s: %s → %s" % ("型" if i.kind == "type" else LABEL[i.kind], code(i.old), code(i.new)))
            lines.append("| %s | %s %s | %s |" % (what, row[0], where, row[1]))
    minor = len([i for i in items if i.minor])
    if minor and not every:
        lines += ["", "書き方や並び順だけの違いが %d 件あります（動作は同じ。`--exact` で表示）。" % minor]
    for t, a, b in hints:
        lines += ["", "> [!WARNING]", "> %s と %s は、改名かもしれません。改名なら %s を付けてください（付けないと、データは移りません）。"
                  % (code(a), code(b), code("--rename %s.%s=%s" % (t, a, b) if t else "--rename-table %s=%s" % (a, b)))]
    return "\n".join(lines) + "\n"


def print_plan(plan, out):
    for t, how in plan.how.items():
        out("  %s%s" % (pad(one(t), 20), how))
    for k in plan.kept:
        out("[残す] %s（消すときは --drop）" % one(k))
    for w in plan.warn:
        out("[注意] " + one(w))
    for s in plan.stop:
        out("[ NG ] " + one(s))


# ---------------------------------------------------------------- コマンド
def cmd_diff(a, out):
    old, new = load(a.old), load(a.new)
    for k, v in (("drop", False), ("fill", []), ("fill_sql", []), ("user_version", None)):
        setattr(a, k, v)
    ren_t, ren_c, _ = Plan.options(argparse.Namespace(old=old, new=new, opt=a))
    items = compare(old, new, ren_t, ren_c)
    real = [i for i in items if not i.minor]
    fmt = "json" if a.json else a.format
    if fmt == "json":
        hints = [OrderedDict([("table", t), ("old", x), ("new", y)]) for t, x, y in rename_hints(old, new, items, ren_t)]
        print(json.dumps(OrderedDict([("same", not real), ("items", [i.json() for i in items]), ("rename_hints", hints)]), ensure_ascii=False, indent=2))
        return 1 if real else 0
    if fmt == "markdown":
        print(markdown(items, rename_hints(old, new, items, ren_t), a.old, a.new, a.exact), end="")
        return 1 if real else 0
    out("%s → %s\n" % (one(str(a.old)), one(str(a.new))))
    print_diff(items, rename_hints(old, new, items, ren_t), out, a.exact)
    if not real:
        out("[ OK ] 構造は同じです。")
        return 0
    out("\n違いが %d 件あります。更新用の SQL は sql、写しでの確認は test で行えます。" % len(real))
    return 1


def make_plan(a, need_db):
    if a.user_version is not None and not 0 < a.user_version < 2 ** 31:
        raise Fail("--user-version は 1 以上の整数で指定してください")
    return Plan(load(a.old, need_db), load(a.new), a)


def cmd_sql(a, out):
    plan = make_plan(a, False)
    err = lambda s="", c=None: print(s, file=sys.stderr)     # 画面に SQL を出すとき、混ざらないようにする
    say = out if a.output else err
    print_plan(plan, say)
    for t, x, y in plan.hints:
        say("[注意] 「%s」と「%s」は改名かもしれません（%s）" % (one(x), one(y), "--rename %s.%s=%s" % (t, x, y) if t else "--rename-table %s=%s" % (x, y)))
    if plan.stop:
        return 1
    if not plan.steps:
        say("[ OK ] 更新は必要ありません。")
        return 0
    sql = plan.script(not a.no_bail)
    if not a.output:
        print(sql, end="")
        return 0
    if os.path.exists(a.output) and not a.force:
        raise Fail("すでにあります。上書きするときは --force を付けてください: %s" % a.output)
    with io.open(a.output, "w", encoding="utf-8", newline="\n") as f:
        f.write(sql)
    out("[ OK ] %s を作りました。test で写しに試してから使ってください。" % a.output)
    return 0


def prepare(a, out):
    plan = make_plan(a, True)
    if not plan.steps and not plan.stop:
        print_plan(plan, out)
        out("[ OK ] 更新は必要ありません。")
        return plan, True, False
    out("更新の内容")
    print_plan(plan, out)
    for t, x, y in plan.hints:
        out("[注意] 「%s」と「%s」は改名かもしれません。そのままでは、データが移りません" % (one(x), one(y)))
        out("         改名なら: " + ("--rename %s.%s=%s" % (one(t), one(x), one(y)) if t else "--rename-table %s=%s" % (one(x), one(y))))
    if plan.stop:
        return plan, False, False
    out("\n写しで試した結果")
    ok, loss = rehearse(a.old, plan, out)
    return plan, ok, loss


def cmd_test(a, out):
    plan, ok, loss = prepare(a, out)
    if plan.steps and ok:
        out("\n[ OK ] 写しでは成功しました。元の DB は変更していません。" + ("値が変わる列を確認してください。" if loss else ""))
    return 0 if ok else 1


def cmd_apply(a, out):
    plan, ok, loss = prepare(a, out)
    if not ok:
        out("\n[ NG ] 更新していません。元の DB はそのままです。")
        return 1
    if not plan.steps:
        return 0
    if plan.hints and not a.not_renamed:
        out("\n[ NG ] 改名かもしれない違いがあるため、更新していません。改名なら --rename、別のものなら --not-renamed を付けてください。")
        return 1
    if loss and not a.allow_change:
        out("\n[ NG ] 値の変わる行があるため、更新していません。問題なければ --allow-change を付けてください。")
        return 1
    if not a.yes:
        out("")
        try:
            ans = input("%s を更新します。よければ yes と入力: " % a.old)
        except EOFError:
            ans = ""
        if ans.strip().lower() != "yes":
            out("やめました。何も変更していません。")
            return 1
    src = Path(a.old).resolve()
    folder = Path(a.backup_dir) if a.backup_dir else src.parent
    if not folder.is_dir():
        raise Fail("控えを置くフォルダがありません: %s" % folder)
    stamp, n = dt.datetime.now().strftime("%Y%m%d-%H%M%S"), 0
    keep = folder / ("%s.%s.bak%s" % (src.stem, stamp, src.suffix))    # 拡張子を変えず、公開フォルダの閲覧制限を保つ
    while keep.exists():
        n += 1
        keep = folder / ("%s.%s-%d.bak%s" % (src.stem, stamp, n, src.suffix))
    con = connect(src, "rw")
    try:
        con.execute("PRAGMA foreign_keys = OFF")
        try:
            con.execute("BEGIN IMMEDIATE")                   # ここから先は、ほかからの書き込みを待たせる
        except sqlite3.OperationalError as e:
            raise Fail("DB が使用中か、書き込めません。システムを止めてから実行してください（%s）" % e)
        try:
            if Schema(con).raw != plan.old.raw:
                raise Fail("確認している間に、DB の構造が変わりました。もう一度実行してください")
            os.close(os.open(str(keep), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            copy_db(src, keep)
            before, fk = before_counts(con, plan), orphans(con)
            execute(con, plan)
            bad = verify(con, plan, before, fk)
            if bad:
                raise Fail("\n    ".join(bad))
            con.execute("COMMIT")
        except BaseException as e:
            if con.in_transaction:
                con.execute("ROLLBACK")
            if isinstance(e, (Fail, sqlite3.Error, OSError, subprocess.CalledProcessError)):
                raise Fail("%s\n    更新を取り消しました。元の DB はそのままです" % e)
            raise
    finally:
        con.close()
    out("\n[ OK ] 更新しました: %s" % a.old)
    out("       控え: %s" % keep)
    out("       戻すときは、システムを止めて、控えを元の名前で置き直してください。")
    return 0


def cmd_dump(a, out):
    s = load(a.db)
    lines = ["-- SQLite の構造  作成: sqlite-schema-diff"]
    if s.version:
        lines += ["", "PRAGMA user_version = %d;" % s.version]
    for t in sorted(s.tables.values(), key=lambda t: t.key):
        lines += ["", t.sql.strip() + ";"]
    for kind in KIND:
        for o in sorted((o for o in s.objs.values() if o.kind == kind), key=lambda o: o.key):
            lines += ["", o.sql.strip() + ";"]
    sql = "\n".join(lines) + "\n"
    if not a.output:
        print(sql, end="")
        return 0
    if os.path.exists(a.output) and not a.force:
        raise Fail("すでにあります。上書きするときは --force を付けてください: %s" % a.output)
    with io.open(a.output, "w", encoding="utf-8", newline="\n") as f:
        f.write(sql)
    out("[ OK ] %s を作りました（表 %d、索引など %d）" % (a.output, len(s.tables), len(s.objs)))
    return 0


def setup_output():
    """日本語を出せない出力先でも落ちないようにする。ファイルやパイプへは UTF-8 で出す"""
    for n in ("stdout", "stderr"):
        s = getattr(sys, n)
        enc = low(getattr(s, "encoding", None) or "").replace("-", "").replace("_", "")
        utf = enc != "utf8" and not s.isatty()
        try:
            if hasattr(s, "reconfigure"):
                s.reconfigure(encoding="utf-8" if utf else s.encoding, errors="replace")
            elif hasattr(s, "buffer"):
                setattr(sys, n, io.TextIOWrapper(s.buffer, encoding="utf-8" if utf else s.encoding, errors="replace", line_buffering=True))
        except (ValueError, OSError):
            pass


def main(argv=None):
    setup_output()
    p = argparse.ArgumentParser(prog="sqlite-schema-diff", description="SQLite の新旧の構造を比べ、データを残したまま新しい構造に直します",
                                epilog="くわしくは https://monou-jp.github.io/SqliteSchemaDiff/ をご覧ください")
    p.add_argument("--version", action="version", version="sqlite-schema-diff %s（SQLite %s）" % (__version__, sqlite3.sqlite_version))
    s = p.add_subparsers(dest="cmd", metavar="コマンド")

    def cmd(name, text, two=True):
        c = s.add_parser(name, help=text, description=text)
        if two:
            c.add_argument("old", metavar="今の構造", help="更新する側の DB（diff と sql では .sql も可）")
            c.add_argument("new", metavar="新しい構造", help="目標にする DB か .sql")
            c.add_argument("--rename", action="append", default=[], metavar="表.前の列=新しい列", help="列の改名（何度でも指定できます）")
            c.add_argument("--rename-table", action="append", default=[], metavar="前の表=新しい表", help="表の改名")
            c.add_argument("--exact", action="store_true", help="書き方や並び順だけの違いも対象にする")
        c.add_argument("--no-color", action="store_true", help="色を付けない")
        return c
    c = cmd("diff", "違いを見る（何も変更しない）")
    c.add_argument("--format", choices=("text", "json", "markdown"), default="text", help="出力の形式（markdown は GitHub の PR などに貼れる）")
    c.add_argument("--json", action="store_true", help="--format json と同じ")
    for name, text in (("sql", "更新用の SQL を作る"), ("test", "写しで更新を試し、データの変化を調べる"), ("apply", "控えを取って、DB を更新する")):
        c = cmd(name, text)
        c.add_argument("--drop", action="store_true", help="新しい構造にない表や列を消す（付けなければ残す）")
        c.add_argument("--fill", action="append", default=[], metavar="表.列=値", help="空の行や新しい列に入れる値")
        c.add_argument("--fill-sql", action="append", default=[], metavar="表.列=式", help="同じく、SQL の式で指定する")
        c.add_argument("--user-version", type=int, metavar="N", help="更新後の user_version")
        if name == "sql":
            c.add_argument("-o", "--output", metavar="FILE", help="書き出すファイル（なければ画面に出す）")
            c.add_argument("--force", action="store_true", help="すでにあるファイルに上書きする")
            c.add_argument("--no-bail", action="store_true", help="sqlite3 コマンド用の .bail on を入れない（Python などから実行するとき）")
        else:
            c.add_argument("--show-values", action="store_true", help="変わる値の例を表示する（個人情報が出ることがあります）")
        if name == "apply":
            c.add_argument("-y", "--yes", action="store_true", help="確認なしで進める")
            c.add_argument("--allow-change", action="store_true", help="値の変わる行があっても進める")
            c.add_argument("--not-renamed", action="store_true", help="改名の候補が出ても、別のものとして進める")
            c.add_argument("--backup-dir", metavar="DIR", help="控えを置くフォルダ（既定: DB と同じ場所）")
    c = cmd("dump", "構造だけを SQL に書き出す", False)
    c.add_argument("db", metavar="DB")
    c.add_argument("-o", "--output", metavar="FILE", help="書き出すファイル")
    c.add_argument("--force", action="store_true", help="すでにあるファイルに上書きする")
    a = p.parse_args(argv)
    if not a.cmd:
        p.print_help()
        return 2
    try:
        return globals()["cmd_" + a.cmd](a, printer(a))
    except Fail as e:
        print("[ NG ] %s" % e, file=sys.stderr)
        return 2
    except sqlite3.Error as e:
        print("[ NG ] DB の処理で失敗しました: %s" % e, file=sys.stderr)
        return 2
    except OSError as e:
        print("[ NG ] ファイルの処理で失敗しました: %s" % e, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n中断しました。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
