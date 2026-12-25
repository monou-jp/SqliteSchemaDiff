import contextlib
import io
import json
import os
import random
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sqlite_schema_diff as ls  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.d), True)

    def db(self, name, sql):
        c = sqlite3.connect(str(self.d / name))
        c.executescript(sql)
        c.close()
        return str(self.d / name)

    def sql(self, name, text):
        (self.d / name).write_bytes(text.encode("utf-8"))
        return str(self.d / name)

    def go(self, *a):
        o, e = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
            try:
                c = ls.main([str(x) for x in a])
            except SystemExit as x:
                c = x.code
        return c, o.getvalue() + e.getvalue()

    def rows(self, path, sql):
        c = sqlite3.connect(path)
        try:
            return c.execute(sql).fetchall()
        finally:
            c.close()

    def up(self, old, new, *a, **k):
        """old を更新し、結果の DB の場所を返す"""
        o, n = self.db("old.db", old), self.sql("new.sql", new)
        c, out = self.go("apply", o, n, "--yes", *a)
        self.assertEqual(c, k.get("code", 0), out)
        self.out = out
        return o


class DiffTest(Base):
    def diff(self, a, b, *x):
        c, o = self.go("diff", self.sql("a.sql", a), self.sql("b.sql", b), "--json", *x)
        r = json.loads(o)
        self.assertEqual(c, 0 if r["same"] else 1)
        return [(i["kind"], i["change"], i["name"]) for i in r["items"] if not i["minor"]]

    def test_same(self):
        self.assertEqual(self.diff("CREATE TABLE t(a INTEGER PRIMARY KEY, b TEXT NOT NULL DEFAULT 'x');",
                                   'create table "T" ( [A] integer primary key , -- コメント\n `b` text default \'x\' not null );'), [])

    def test_harmless(self):
        self.assertEqual(self.diff("CREATE TABLE t(a VARCHAR(50), b INT);", "CREATE TABLE t(b INTEGER, a TEXT);"), [])

    def test_pk_type_matters(self):
        self.assertEqual(self.diff("CREATE TABLE t(a INT PRIMARY KEY);", "CREATE TABLE t(a INTEGER PRIMARY KEY);"), [("type", "change", "a")])
        self.assertEqual(self.diff("CREATE TABLE t(a INT, PRIMARY KEY(a));", "CREATE TABLE t(a INTEGER, PRIMARY KEY(a));"), [("type", "change", "a")])

    def test_string_case(self):
        self.assertEqual(self.diff("CREATE TABLE t(a DEFAULT 'A');", "CREATE TABLE t(a DEFAULT 'a');"), [("default", "change", "a")])
        self.assertEqual(self.diff("CREATE TABLE t(a DEFAULT 'A');", 'CREATE TABLE t(a DEFAULT "A");'), [])

    def test_fullwidth_names(self):
        self.assertEqual(len(self.diff("CREATE TABLE t(Ａ);", "CREATE TABLE t(ａ);")), 2)

    def test_clauses(self):
        a = "CREATE TABLE p(id INTEGER PRIMARY KEY);CREATE TABLE t(a INTEGER REFERENCES p(id) %s, b TEXT);"
        self.assertEqual(self.diff(a % "ON DELETE SET NULL ON UPDATE SET DEFAULT NOT DEFERRABLE NOT NULL", a % "NOT NULL ON CONFLICT ABORT"),
                         [("not", "change", "a"), ("references", "change", "a")])

    def test_constraints_and_options(self):
        self.assertEqual(self.diff("CREATE TABLE t(a, b, UNIQUE(a), CONSTRAINT x CHECK(a > 0));", "CREATE TABLE t(a, b, CHECK (a>0), UNIQUE(a,b), PRIMARY KEY(a)) WITHOUT ROWID;"),
                         [("constraint", "remove", "unique ( a )"), ("constraint", "add", "unique ( a , b )"), ("constraint", "add", "primary key ( a )"), ("option", "change", "t")])

    def test_text_and_exit(self):
        c, o = self.go("diff", self.sql("a.sql", "CREATE TABLE 患者(id INTEGER PRIMARY KEY, 氏名 TEXT);"), self.sql("b.sql", "CREATE TABLE 患者(id INTEGER PRIMARY KEY, 名前 TEXT);"))
        self.assertEqual(c, 1)
        self.assertIn("--rename 患者.氏名=名前", o)

    def test_cp932_and_dot(self):
        p = self.d / "s.sql"
        p.write_bytes(".mode box\nCREATE TABLE 患者(氏名 TEXT);".encode("cp932"))
        self.assertEqual(self.go("diff", p, self.sql("b.sql", "CREATE TABLE 患者(氏名 TEXT);"))[0], 0)

    def test_markdown(self):
        a = self.sql("a.sql", "CREATE TABLE 患者(id INTEGER PRIMARY KEY, 氏名 TEXT, x);CREATE TABLE gone(a);")
        b = self.sql("b.sql", "CREATE TABLE 患者(id INTEGER PRIMARY KEY, 名前 TEXT, x NOT NULL DEFAULT 'a|`b');CREATE INDEX i ON 患者(x);")
        c, o = self.go("diff", a, b, "--format", "markdown")
        self.assertEqual(c, 1)
        self.assertIn("| 変更 | 対象 | 内容 |", o)
        self.assertIn("| 削除 | 表 `gone` | 1 列 |", o)
        self.assertIn("`` 'a\\|`b' ``", o)                         # 表を崩さない
        self.assertIn("> [!WARNING]", o)
        for line in o.splitlines():
            if line.startswith("| "):
                self.assertEqual(len(re.findall(r"(?<!\\)\|", line)), 4, line)
        c, o = self.go("diff", a, a, "--format", "markdown")
        self.assertEqual((c, "構造は同じです。" in o), (0, True))

    def test_json_hints(self):
        c, o = self.go("diff", self.sql("a.sql", "CREATE TABLE t(a TEXT);"), self.sql("b.sql", "CREATE TABLE t(b TEXT);"), "--json")
        self.assertEqual(json.loads(o)["rename_hints"], [{"table": "t", "old": "a", "new": "b"}])


class SafetyTest(Base):
    def test_sql_file_cannot_loop_forever(self):
        old, ls.SQL_TIMEOUT = ls.SQL_TIMEOUT, 1
        self.addCleanup(setattr, ls, "SQL_TIMEOUT", old)
        s = self.sql("a.sql", "CREATE TABLE t(a);WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT count(*) FROM c;")
        c, o = self.go("diff", s, s)
        self.assertEqual(c, 2)
        self.assertIn("秒たっても終わりません", o)

    def test_folder(self):
        c, o = self.go("diff", self.d, self.sql("a.sql", ""))
        self.assertEqual(c, 2)
        self.assertIn("フォルダではなく", o)

    def test_odd_file_names(self):
        for name in ("a b#c%25d 日本.db", "x;y'z.db"):
            o = self.db(name, "CREATE TABLE t(a);INSERT INTO t VALUES(1);")
            self.assertEqual(self.go("apply", o, self.sql("n.sql", "CREATE TABLE t(a NOT NULL);"), "--yes")[0], 0, name)
            self.assertEqual(self.rows(o, "SELECT a FROM t"), [(1,)])

    @unittest.skipUnless(os.name == "nt", "Windows だけ")
    def test_unc_path(self):
        """ネットワークの場所（\\\\server\\share\\...）でも開ける"""
        o = self.db("old.db", "CREATE TABLE t(a);")
        p = os.path.abspath(o)
        unc = "\\\\localhost\\%s$%s" % (p[0], p[2:])
        if not os.path.exists(unc):
            self.skipTest("管理用の共有が使えません")
        self.assertEqual(self.go("diff", unc, self.sql("n.sql", "CREATE TABLE t(a);"))[0], 0)

    def test_sql_file_cannot_touch_files(self):
        t = self.d / "x.db"
        for s in ("ATTACH '%s' AS x; CREATE TABLE x.t(a);" % t, "CREATE TABLE t(a); VACUUM INTO '%s';" % t):
            c, o = self.go("diff", self.sql("a.sql", s), self.sql("b.sql", ""))
            self.assertEqual(c, 2, o)
            self.assertFalse(t.exists())

    def test_not_sqlite(self):
        (self.d / "x").write_bytes(os.urandom(10) + b"\0" * 10)
        self.assertEqual(self.go("diff", self.d / "x", self.d / "x")[0], 2)
        self.assertEqual(self.go("diff", self.d / "none", self.d / "x")[0], 2)
        self.assertFalse((self.d / "none").exists())

    def test_diff_and_test_do_not_write(self):
        o = self.db("old.db", "CREATE TABLE t(a INTEGER PRIMARY KEY, b);INSERT INTO t VALUES(1,2);")
        n = self.sql("new.sql", "CREATE TABLE t(a INTEGER PRIMARY KEY, b TEXT NOT NULL);")
        x = Path(o).read_bytes()
        self.go("diff", o, n)
        self.assertEqual(self.go("test", o, n)[0], 0)
        self.assertEqual(Path(o).read_bytes(), x)
        self.assertEqual(sorted(p.name for p in self.d.iterdir()), ["new.sql", "old.db"])

    def test_newline_in_name(self):
        """名前に改行があっても、コメントの外に出ない"""
        n = self.sql("new.sql", 'CREATE TABLE "a\nDROP TABLE t; --"(x);CREATE TABLE t(a);')
        o = self.db("old.db", "CREATE TABLE t(a);")
        c, out = self.go("sql", o, n, "--no-bail")
        self.assertNotIn("\nDROP TABLE t; --」", out)
        self.assertEqual(self.go("apply", o, n, "--yes")[0], 0)
        self.assertEqual(len(ls.load(o).tables), 2)

    def test_bail(self):
        o, n = self.db("old.db", "CREATE TABLE t(a);INSERT INTO t VALUES(NULL);"), self.sql("new.sql", "CREATE TABLE t(a NOT NULL);")
        f = self.d / "m.sql"
        self.assertEqual(self.go("sql", o, n, "-o", f)[0], 0)
        self.assertIn("\n.bail on\n", f.read_text(encoding="utf-8"))
        self.assertEqual(self.go("sql", o, n, "-o", f)[0], 2)       # 上書きしない
        c = sqlite3.connect(o)
        self.addCleanup(c.close)
        with self.assertRaises(sqlite3.Error):
            c.executescript(f.read_text(encoding="utf-8"))          # .bail が文法エラーになり、何も起きない
        self.assertEqual(c.execute("SELECT count(*) FROM t").fetchone()[0], 1)


class ApplyTest(Base):
    def test_add_only(self):
        o = self.up("CREATE TABLE t(id INTEGER PRIMARY KEY);INSERT INTO t VALUES(5);", "CREATE TABLE t(id INTEGER PRIMARY KEY, a TEXT NOT NULL DEFAULT 'x', b INTEGER, CHECK(id>0));CREATE INDEX i ON t(b);")
        self.assertEqual(self.rows(o, "SELECT * FROM t"), [(5, "x", None)])
        bak = [p for p in self.d.iterdir() if ".bak" in p.name]
        self.assertEqual(len(bak), 1)
        self.assertEqual(self.rows(str(bak[0]), "SELECT * FROM t"), [(5,)])
        self.assertEqual(self.go("apply", o, self.d / "new.sql", "--yes")[0], 0)
        self.assertEqual(len([p for p in self.d.iterdir() if ".bak" in p.name]), 1)     # 変更がなければ控えも作らない

    def test_cascade_is_not_fired(self):
        o = self.up("CREATE TABLE p(id INTEGER PRIMARY KEY, n INTEGER);CREATE TABLE c(id INTEGER PRIMARY KEY, p REFERENCES p(id) ON DELETE CASCADE);"
                    "INSERT INTO p VALUES(1,1);INSERT INTO c VALUES(1,1);",
                    "CREATE TABLE p(id INTEGER PRIMARY KEY, n TEXT);CREATE TABLE c(id INTEGER PRIMARY KEY, p REFERENCES p(id) ON DELETE CASCADE);")
        self.assertEqual(self.rows(o, "SELECT count(*) FROM c"), [(1,)])
        self.assertEqual(self.rows(o, "PRAGMA foreign_key_list(c)")[0][2], "p")

    def test_autoincrement(self):
        o = self.up("CREATE TABLE t(id INTEGER PRIMARY KEY AUTOINCREMENT, a);INSERT INTO t(a) VALUES(1),(2),(3);DELETE FROM t;",
                    "CREATE TABLE t(id INTEGER PRIMARY KEY AUTOINCREMENT, a TEXT NOT NULL);")
        c = sqlite3.connect(o)
        c.execute("INSERT INTO t(a) VALUES('x')")
        self.assertEqual(c.execute("SELECT id FROM t").fetchall(), [(4,)])
        c.close()

    def test_rowid(self):
        o = self.up("CREATE TABLE t(a);INSERT INTO t VALUES(1),(2),(3);DELETE FROM t WHERE a=2;", "CREATE TABLE t(a TEXT NOT NULL);")
        self.assertEqual(self.rows(o, "SELECT rowid, a FROM t"), [(1, "1"), (3, "3")])

    def test_rename(self):
        o = self.up("CREATE TABLE old(id INTEGER PRIMARY KEY AUTOINCREMENT, a TEXT);INSERT INTO old(a) VALUES('x');CREATE TABLE c(o REFERENCES old(id));INSERT INTO c VALUES(1);",
                    "CREATE TABLE new(id INTEGER PRIMARY KEY AUTOINCREMENT, b TEXT);CREATE TABLE c(o REFERENCES new(id));", "--rename-table", "old=new", "--rename", "new.a=b")
        self.assertEqual(self.rows(o, "SELECT * FROM new"), [(1, "x")])
        self.assertEqual(self.rows(o, "SELECT name, seq FROM sqlite_sequence"), [("new", 1)])
        self.assertEqual(self.rows(o, "PRAGMA foreign_key_check"), [])

    def test_possible_rename_is_stopped(self):
        o = self.up("CREATE TABLE t(id INTEGER PRIMARY KEY, a TEXT);INSERT INTO t VALUES(1,'x');", "CREATE TABLE t(id INTEGER PRIMARY KEY, b TEXT);", "--drop", code=1)
        self.assertIn("--rename t.a=b", self.out)
        self.assertEqual(self.rows(o, "SELECT a FROM t"), [("x",)])
        self.assertEqual(self.go("apply", o, self.d / "new.sql", "--yes", "--not-renamed")[0], 0)
        self.assertEqual(self.rows(o, "SELECT a, b FROM t"), [("x", None)])

    def test_keep_and_drop(self):
        old = "CREATE TABLE t(a INTEGER, b TEXT);CREATE TABLE gone(x);INSERT INTO t VALUES(1,'b');CREATE INDEX i ON t(b);CREATE VIEW w AS SELECT b FROM t;"
        new = "CREATE TABLE t(a TEXT /* , */ -- 最後\n);"
        o = self.up(old, new)
        self.assertEqual(self.rows(o, "SELECT a, b FROM t"), [("1", "b")])
        self.assertEqual(self.rows(o, "SELECT b FROM w"), [("b",)])
        self.assertIn("[残す] 表 gone", self.out)
        self.assertEqual(self.go("apply", o, self.d / "new.sql", "--yes", "--drop")[0], 0)
        self.assertEqual(self.rows(o, "SELECT name FROM sqlite_master"), [("t",)])
        self.assertEqual(self.rows(o, "SELECT * FROM t"), [("1",)])

    def test_fill(self):
        old, new = "CREATE TABLE t(a TEXT, b TEXT);INSERT INTO t VALUES(NULL,'1'),('z','2');", "CREATE TABLE t(a TEXT NOT NULL DEFAULT '未', b TEXT, c TEXT NOT NULL, d TEXT);"
        self.up(old, new, code=1)
        self.assertIn("--fill t.c=値", self.out)
        os.remove(str(self.d / "old.db"))
        o = self.up(old, new, "--fill", "t.c=it's", "--fill-sql", "t.d=b || '号'")
        self.assertEqual(self.rows(o, "SELECT * FROM t"), [("未", "1", "it's", "1号"), ("z", "2", "it's", "2号")])
        self.assertIn("a: 空の 1 件", self.out)

    def test_failure_leaves_db(self):
        for old, new, word in (("CREATE TABLE t(a);INSERT INTO t VALUES(1),(1);", "CREATE TABLE t(a UNIQUE);", "重複"),
                               ("CREATE TABLE t(a);INSERT INTO t VALUES(1),(1);", "CREATE TABLE t(a);CREATE UNIQUE INDEX i ON t(a);", "重複"),
                               ("CREATE TABLE t(a);INSERT INTO t VALUES(NULL);", "CREATE TABLE t(a NOT NULL);", "--fill t.a=値"),
                               ("CREATE TABLE t(a);INSERT INTO t VALUES(-1);", "CREATE TABLE t(a CHECK(a>0));", "制限")):
            o = self.up(old, new, code=2)
            self.assertIn(word, self.out)
            self.assertEqual(len(self.rows(o, "SELECT * FROM t")), old.count("(1)") + old.count("(-1)") + old.count("(NULL)"))
            self.assertIn("CREATE TABLE t(a)", self.rows(o, "SELECT sql FROM sqlite_master WHERE type='table'")[0][0])
            self.assertEqual(sorted(p.name for p in self.d.iterdir()), ["new.sql", "old.db"])
            os.remove(o)

    def test_value_change_is_stopped(self):
        old, new = "CREATE TABLE t(id INTEGER PRIMARY KEY, a TEXT);INSERT INTO t VALUES(1,'001'),(2,'12'),(3,'abc');", "CREATE TABLE t(id INTEGER PRIMARY KEY, a INTEGER);"
        o = self.up(old, new, code=1)
        self.assertIn("a: 1 件の値が変わります", self.out)
        self.assertNotIn("001", self.out)
        self.assertEqual(self.rows(o, "SELECT a FROM t WHERE id=1"), [("001",)])
        self.assertIn("'001' → '1'", self.go("test", o, self.d / "new.sql", "--show-values")[1])
        self.assertEqual(self.go("apply", o, self.d / "new.sql", "--yes", "--allow-change")[0], 0)
        self.assertEqual(self.rows(o, "SELECT a FROM t"), [(1,), (12,), ("abc",)])

    def test_triggers_do_not_fire(self):
        x = "CREATE TABLE log(a);CREATE VIEW v AS SELECT a FROM t;CREATE TRIGGER r AFTER DELETE ON t BEGIN INSERT INTO log VALUES('d;'); END;CREATE TRIGGER vi INSTEAD OF INSERT ON v BEGIN INSERT INTO t(a) VALUES(new.a); END;"
        o = self.up("CREATE TABLE t(a);INSERT INTO t VALUES(1);" + x, "CREATE TABLE t(a NOT NULL);" + x)
        self.assertEqual(self.rows(o, "SELECT * FROM log"), [])
        self.assertEqual(len(ls.load(o).objs), 3)

    def test_existing_orphans_are_allowed(self):
        a = "CREATE TABLE p(id INTEGER PRIMARY KEY);CREATE TABLE c(p %s REFERENCES p(id));"
        self.up(a % "INTEGER" + "INSERT INTO c VALUES(9);", a % "INTEGER NOT NULL")

    def test_locked(self):
        o, n = self.db("old.db", "CREATE TABLE t(a);"), self.sql("new.sql", "CREATE TABLE t(a, b);")
        c = sqlite3.connect(o, isolation_level=None)
        self.addCleanup(c.close)
        c.execute("BEGIN IMMEDIATE")
        real = ls.connect
        self.addCleanup(setattr, ls, "connect", real)

        def quick(*a):
            k = real(*a)
            k.execute("PRAGMA busy_timeout = 50")
            return k
        ls.connect = quick
        r, out = self.go("apply", o, n, "--yes")
        self.assertEqual(r, 2)
        self.assertIn("使用中", out)

    def test_wal(self):
        o, n = self.db("old.db", "CREATE TABLE t(a);"), self.sql("new.sql", "CREATE TABLE t(a TEXT NOT NULL);")
        c = sqlite3.connect(o)
        self.addCleanup(c.close)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("INSERT INTO t VALUES('x')")
        c.commit()
        if sys.version_info < (3, 7):
            return
        r, out = self.go("apply", o, n, "--yes")
        self.assertEqual(r, 0, out)
        self.assertEqual(c.execute("SELECT a FROM t").fetchall(), [("x",)])

    def test_virtual(self):
        try:
            o = self.db("old.db", "CREATE VIRTUAL TABLE f USING fts5(a);INSERT INTO f VALUES('x');CREATE TABLE t(a);")
        except sqlite3.Error:
            self.skipTest("fts5 なし")
        self.assertEqual(self.go("apply", o, self.sql("n.sql", "CREATE VIRTUAL TABLE f USING fts5(a);CREATE TABLE t(a TEXT NOT NULL);"), "--yes")[0], 0)
        self.assertEqual(self.rows(o, "SELECT a FROM f WHERE f MATCH 'x'"), [("x",)])
        self.assertEqual(self.go("sql", o, self.sql("n2.sql", "CREATE VIRTUAL TABLE f USING fts5(a, b);"))[0], 1)

    def test_dump_roundtrip(self):
        o = self.db("old.db", "PRAGMA user_version=7;CREATE TABLE b(x);CREATE TABLE a(y);CREATE INDEX i ON a(y);CREATE TRIGGER t AFTER INSERT ON a BEGIN SELECT 1; END;")
        f = self.d / "s.sql"
        self.assertEqual(self.go("dump", o, "-o", f)[0], 0)
        c, out = self.go("diff", o, f)
        self.assertEqual(c, 0, out)


NAMES = ["id", "氏名", "Order", "a b", 'q"t', "x1", "group", "値", "c9", "d'e"]


class RandomTest(Base):
    """でたらめな構造とデータで、更新後の構造が一致し、残る列の値が変わらないことを確かめる"""
    N = int(os.environ.get("SCHEMA_DIFF_RANDOM", "60"))

    def schema(self, r, base=None):
        cols = dict(base) if base else {}
        for n in list(cols):
            if r.random() < .25:
                del cols[n]
        for n in r.sample(NAMES, r.randint(1, 5)):
            d = r.choice(["", " DEFAULT 5", " DEFAULT 'x,)y'", " DEFAULT (1+2)", " DEFAULT CURRENT_DATE", ' DEFAULT "s"'])
            nn = " NOT NULL" if d and r.random() < .5 else ""
            cols[n] = r.choice(["TEXT", "", "BLOB", "VARCHAR(10)"]) + (nn + d if r.random() < .5 else d + nn) + r.choice(["", " -- , ) コメント\n", " /* ( */", " COLLATE NOCASE"])
        items = list(cols.items())
        r.shuffle(items)
        defs = [ls.q(n) + " " + c for n, c in items]
        head = r.choice([None, '"pk" INTEGER PRIMARY KEY', '"pk" INTEGER PRIMARY KEY AUTOINCREMENT']) if base is None else self.head
        self.head = head
        if head:
            defs.insert(0, head)
        s = "CREATE TABLE \"表 '1\"(%s);\n" % ",".join(defs)
        for i, (n, _) in enumerate(items):
            if r.random() < .3:
                s += 'CREATE INDEX "i%d" ON "表 \'1"(%s);\n' % (i, ls.q(n))
        if r.random() < .5:
            s += "CREATE VIEW v AS SELECT * FROM \"表 '1\";CREATE TABLE lg(x);CREATE TRIGGER tr AFTER INSERT ON \"表 '1\" BEGIN INSERT INTO lg VALUES(1); END;"
        return cols, s

    def test_random(self):
        for seed in range(self.N):
            r = random.Random(seed)
            c1, s1 = self.schema(r)
            c2, s2 = self.schema(r, c1)
            o = self.db("r.db", s1)
            c = sqlite3.connect(o)
            t = "\"表 '1\""
            for i in range(r.randint(0, 6)):
                c.execute("INSERT INTO %s (%s) VALUES (%s)" % (t, ",".join(map(ls.q, c1)), ",".join("?" * len(c1))), [r.choice(["001", "あ", "", b"\xff\x00", "1.50"]) for _ in c1])
            if r.random() < .5:
                c.execute("DELETE FROM %s WHERE rowid = 2" % t)
            c.commit()
            both = [n for n in c1 if n in c2]
            pick = "SELECT %s FROM %s ORDER BY rowid" % (",".join(["rowid"] + list(map(ls.q, both))), t)
            x = c.execute(pick).fetchall()
            c.close()
            n = self.sql("r.sql", s2)
            drop = ["--drop"] if r.random() < .5 else []
            code, out = self.go("apply", o, n, "--yes", "--not-renamed", *drop)
            self.assertEqual(code, 0, "seed %d\n%s\n%s\n%s" % (seed, s1, s2, out))
            self.assertEqual(self.rows(o, pick), x, "seed %d" % seed)
            code, out = self.go("diff", o, n, "--json")
            left = [i for i in json.loads(out)["items"] if not i["minor"]]
            self.assertTrue(all(i["change"] == "remove" and not drop for i in left), (seed, left))
            for p in self.d.iterdir():
                p.unlink()


if __name__ == "__main__":
    unittest.main()
