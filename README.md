# sqlite-schema-diff

> SQLite の新旧の構造を比べ、データを残したまま新しい構造に直すツール

[![test](https://github.com/monou-jp/SqliteSchemaDiff/actions/workflows/test.yml/badge.svg)](https://github.com/monou-jp/SqliteSchemaDiff/actions/workflows/test.yml) [![License: BSD 3-Clause](https://img.shields.io/badge/License-BSD%203--Clause-blue.svg)](LICENSE) ![Python 3.6+](https://img.shields.io/badge/Python-3.6%2B-blue.svg) ![依存](https://img.shields.io/badge/dependencies-none-green.svg) ![1ファイル](https://img.shields.io/badge/single--file-yes-green.svg)

システムを更新したら、「no such column」で動かない。納品先の DB だけ、列が足りない。sqlite-schema-diff は、今の DB と新しい構造を比べて違いを見せ、データを残したまま直します。本番に触る前に写しで試し、値が変わる行まで知らせます。

![違いを見る](docs/img/diff.png)

**画像つきの説明: <https://monou-jp.github.io/SqliteSchemaDiff/>**

## 目次

- [どんなツールか](#どんなツールか)
- [インストール](#インストール)
- [まず試す](#まず試す)
- [使い方](#使い方)
- [CI で構造のずれを見つける（GitHub Action）](#ci-で構造のずれを見つけるgithub-action)
- [安全のための仕組み](#安全のための仕組み)
- [注意点](#注意点)
- [開発](#開発)

## どんなツールか

SQLite の DB の「入れ物の形」を扱うツールです。表や列などの構造を2つの DB で比べ、違いを表示します。さらに、今の DB に入っているデータを残したまま、新しい構造に直せます。データの中身を比べるツールは [SqliteDataDiff](https://github.com/monou-jp/SqliteDataDiff) です。

![今の DB と新しい構造を比べ、データを残したまま直す](docs/img/hero.svg)

### こんなときに

- システムの更新で列や表が増えたが、納品先の DB をどう直すか、毎回手で SQL を書いている
- 開発用と本番の DB の構造が、いつの間にか違っている
- SQLite で、列の型や必須（NOT NULL）を後から変えたい
- 構造の変更を、SQL のファイルとして Git に残したい
- プルリクエストで、DB の構造がどう変わるかをレビューしたい

### 解決できること

| 困りごと | sqlite-schema-diff では |
|---|---|
| 更新したら「no such column」で動かなくなった | 足りない列や表を見つけて、データを残したまま足す |
| SQLite では、列の型や必須を後から変えられない | 表を作り直してデータを移す手順を、自動で組み立てる |
| 手で書いた更新用の SQL が、本番で失敗しないか不安 | 本番の写しで試し、件数と値の変化まで確かめてから更新する |
| 更新に失敗して、途中の状態で止まった | 途中で失敗したら全部を取り消し、控えも残す |
| 構造の変更がレビューで見落とされる | CI で違いを表にして、ジョブの概要に出す |

### 使い方の流れ

![比べる → 写しで試す → 更新する](docs/img/flow.svg)

## インストール

必要なのは **Python 3.6 以上** だけです。追加のライブラリはいりません。Windows・macOS・Linux で動きます。

### A. 1ファイルを置く（いちばん簡単）

`sqlite_schema_diff.py` を、使いたい場所に置くだけです。レンタルサーバなど、pip を使えない場所でも動きます。

```sh
curl -O https://raw.githubusercontent.com/monou-jp/SqliteSchemaDiff/main/sqlite_schema_diff.py
python3 sqlite_schema_diff.py --version
```

Windows の PowerShell では次のとおりです。

```powershell
Invoke-WebRequest https://raw.githubusercontent.com/monou-jp/SqliteSchemaDiff/main/sqlite_schema_diff.py -OutFile sqlite_schema_diff.py
python sqlite_schema_diff.py --version
```

### B. コマンドとして入れる（Python 3.7 以上）

入れたあとは、どこからでも `sqlite-schema-diff` で呼び出せます。

```sh
python3 -m pip install git+https://github.com/monou-jp/SqliteSchemaDiff
sqlite-schema-diff --version
```

[pipx](https://pipx.pypa.io/) を使うと、ほかの環境を汚さずに入れられます: `pipx install git+https://github.com/monou-jp/SqliteSchemaDiff`

> このあとの例は `python3 sqlite_schema_diff.py` と書いています。B で入れた場合は `sqlite-schema-diff` に読み替えてください。Windows では `python3` を `python` にしてください。

## まず試す

見本の DB を作って、手元で試せます。見本の人名などは架空のものです。

```sh
git clone https://github.com/monou-jp/SqliteSchemaDiff
cd SqliteSchemaDiff

# 1. 見本を作る（sample/app.db、sample/schema.sql、sample/schema_risky.sql）
python3 examples/make_sample.py

# 2. 違いを見る（何も変更しない）
python3 sqlite_schema_diff.py diff sample/app.db sample/schema.sql

# 3. 写しで試す。「氏名」から「名前」への改名を指定する
python3 sqlite_schema_diff.py test sample/app.db sample/schema.sql --rename 患者.氏名=名前

# 4. 値が変わってしまう構造だと、どう知らせるか見る
python3 sqlite_schema_diff.py test sample/app.db sample/schema_risky.sql --rename 患者.氏名=名前 --show-values

# 5. 更新する（控えを取ってから）
python3 sqlite_schema_diff.py apply sample/app.db sample/schema.sql --rename 患者.氏名=名前
```

試し終わったら、`sample` フォルダを消せば元どおりです。

## 使い方

### コマンド

| コマンド | 内容 | DB を変えるか |
|---|---|---|
| `diff 今 新しい` | 違いを見る | 変えない |
| `sql 今 新しい -o migrate.sql` | 更新用の SQL を作る | 変えない |
| `test 今 新しい` | 写しで更新を試し、件数と値の変化を調べる | 変えない |
| `apply 今 新しい` | 控えを取って、DB を更新する | **変える** |
| `dump DB -o schema.sql` | 構造だけを SQL に書き出す | 変えない |

「新しい」には、DB と、`CREATE TABLE` などを書いた `.sql` ファイルのどちらも使えます。`diff` と `sql` では、「今」にも `.sql` を使えます。

### 指定（オプション）

| 指定 | 使えるコマンド | 内容 |
|---|---|---|
| `--rename 表.前の列=新しい列` | diff sql test apply | 列の改名を指定する（何度でも指定可） |
| `--rename-table 前の表=新しい表` | diff sql test apply | 表の改名を指定する |
| `--exact` | diff sql test apply | 書き方や列の並び順だけの違いも対象にする |
| `--format text\|json\|markdown` | diff | 出力の形式。`markdown` は GitHub の PR などに貼れる |
| `--json` | diff | `--format json` と同じ |
| `--drop` | sql test apply | 新しい構造にない表や列を消す（付けなければ残す） |
| `--fill 表.列=値` | sql test apply | 空（NULL）の行や、新しい必須の列に入れる値 |
| `--fill-sql 表.列=式` | sql test apply | 同じく、SQL の式で指定する（例 `患者.登録日=date('now')`） |
| `--user-version N` | sql test apply | 更新後の `PRAGMA user_version` |
| `-o FILE` / `--force` | sql dump | 書き出すファイル / 上書きを許す |
| `--no-bail` | sql | `.bail on` を入れない（Python などから実行するとき） |
| `--show-values` | test apply | 変わる値の例を表示する（個人情報が出ることがあります） |
| `-y` / `--yes` | apply | 確認なしで進める |
| `--allow-change` | apply | 値の変わる行があっても進める |
| `--not-renamed` | apply | 改名の候補が出ても、別のものとして進める |
| `--backup-dir DIR` | apply | 控えを置くフォルダ（既定: DB と同じ場所） |
| `--no-color` | すべて | 色を付けない（環境変数 `NO_COLOR` でも可） |

すべての指定は `python3 sqlite_schema_diff.py コマンド --help` で確認できます。

### 画面の例

写しで試してから、更新する:

![写しで試してから、更新する](docs/img/apply.png)

値が変わってしまう変更を見つける（「00001」が「1」になる）:

![値が変わってしまう変更を見つける](docs/img/test.png)

更新用の SQL:

![更新用の SQL](docs/img/sql.png)

### 新しい構造の用意のしかた

開発用の DB から、構造だけを書き出せます。データは入りません。このファイルを Git に入れておくと、構造の変更を後から追えます。

```sh
python3 sqlite_schema_diff.py dump dev.db -o schema.sql
```

ORM を使っている場合は、空の DB に表を作り、それを新しい構造として渡します。Peewee の例です。

```python
from peewee import SqliteDatabase
from models import MODELS          # 自分のモデルの一覧

db = SqliteDatabase('new.db')
db.bind(MODELS)
db.create_tables(MODELS)
```

```sh
python3 sqlite_schema_diff.py diff app.db new.db
```

### 納品先の更新に組み込む

`--yes` を付けると、確認を待たずに進みます。値の変わる行や、改名かもしれない違いがあれば、更新せずに終了コード 0 以外で止まります。更新ツールの [safeup](https://monou-jp.github.io/safeup/) を使っている場合は、`safeup.json` に書けます。

```json
{
  "databases": ["data/app.db"],
  "migrate": ["python", "sqlite_schema_diff.py", "apply", "data/app.db", "schema.sql", "--yes"]
}
```

### 終了コード

| コード | 意味 |
|---|---|
| 0 | 違いがない、または成功 |
| 1 | 違いがある（diff）、または判断が必要で更新していない（test・apply） |
| 2 | 指定の間違いや、処理の失敗 |
| 130 | Ctrl+C で中断した |

## CI で構造のずれを見つける（GitHub Action）

リポジトリの `schema.sql` と、マイグレーションで作った DB の構造がずれていないかを、プルリクエストごとに確かめられます。違いはジョブの概要に表で出ます。

```yaml
# .github/workflows/schema.yml
name: schema
on: [pull_request]
permissions:
  contents: read
jobs:
  schema:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
      - run: python3 scripts/build_db.py build/app.db   # 自分の手順で DB を作る
      - uses: monou-jp/SqliteSchemaDiff@v1.1.0
        with:
          old: build/app.db
          new: schema.sql
          # args: --exact             # diff に足す指定
          # fail-on-diff: "false"     # 違いがあっても失敗にしない
```

| 入力 | 内容 | 既定 |
|---|---|---|
| `old` | 比べる元（DB か .sql） | 必須 |
| `new` | 目標にする構造（DB か .sql） | 必須 |
| `args` | diff に足す指定（空白で区切る） | なし |
| `fail-on-diff` | 違いがあるとき、ステップを失敗にするか | `true` |

出力の `changed`（`true` / `false`）と `report`（Markdown のファイル）は、あとのステップで使えます。

![ジョブの概要の表示例](docs/img/summary.png)

GitHub Actions 以外でも、`diff --format markdown` の結果をそのまま PR のコメントなどに貼れます。`diff --json` は、ほかのプログラムで読むときに使えます。

## 安全のための仕組み

- **消さない**: 新しい構造にない表や列は残します。消すのは `--drop` を付けたときだけです。
- **写しで試す**: `test` と `apply` は、まず DB の写しで更新し、件数・外部キー・DB の検査・値の変化を確かめます。
- **控えと取り消し**: `apply` は更新の前に控えを取り、1つのトランザクションで更新します。途中で失敗したら、全部を取り消します。
- **ほかの書き込みを待たせる**: 更新の間は書き込みのロックを持ち、確認したあとに構造が変わっていたら止まります。
- **改名を勝手に決めない**: 改名かもしれない違いがあると、`apply` は止まって指定を求めます。
- **値を表示しない**: 変わる値の例は、`--show-values` を付けたときだけ出します。
- **.sql を安全に読む**: `.sql` はメモリー上で読み、ほかのファイルに触る命令（`ATTACH`・`VACUUM INTO` など）を拒否します。終わらない SQL は 60 秒で止めます。

くわしくは [SECURITY.md](SECURITY.md) をご覧ください。

## 注意点

- **apply の間は、システムを止めてください。** 更新中の書き込みは待たされます。更新の後に古いプログラムが動くと、エラーになることがあります。
- 控えは、DB と同じ場所に `app.日時.bak.db` の名前で作ります。公開フォルダの中にある場合は、`--backup-dir` で外に置いてください。自動では消しません。
- 改名は自動で決めません。候補が出ると apply は止まります。改名なら `--rename`、別のものなら `--not-renamed` を付けてください。
- 必須（NOT NULL）で既定値のある列に変えると、空の行には既定値を入れます。既定値がなければ `--fill` で決めてください。
- 列の名前が変わったために戻せないトリガー・ビュー・索引は、注意を出したうえで外します（元の定義は控えに残ります）。
- `sql` で作った SQL は、先頭の `.bail on` を消さずに `sqlite3` コマンドで実行してください。Python から実行するときは `--no-bail` で作り、例外が出たら取り消してください。
- 全文検索（FTS）などの仮想表は、比較だけです。変更があれば止まるので、手作業で作り直してください。
- 独自の関数や照合順序を使う DB、暗号化した DB（SQLCipher など）には対応していません。
- `.sql` の中の `.read` などの sqlite3 コマンド用の指示は読み飛ばします。1つのファイルにまとめてください。
- Python 3.6 では、WAL を使う DB の更新はできません（安全に写しを作れないため）。3.7 以上を使ってください。

## 開発

```sh
python -m unittest discover -s tests                     # テスト
python scripts/make_screenshots.py                       # docs/img の画面の画像を作り直す（Chrome が必要）
```

ファイルの配置:

```
sqlite_schema_diff.py     本体（これだけで動きます）
action.yml                GitHub Action
tests/                    テスト
examples/make_sample.py   試すための見本を作る
scripts/                  開発用の道具（スクリーンショットの作成）
docs/                     GitHub Pages の説明ページ
```

参加のしかたは [CONTRIBUTING.md](CONTRIBUTING.md)、変更の記録は [CHANGELOG.md](CHANGELOG.md) をご覧ください。脆弱性は [SECURITY.md](SECURITY.md) の方法で、非公開でお知らせください。

## ライセンス

[BSD 3-Clause License](LICENSE)

SQLite は Hipp, Wyrick & Company, Inc. の登録商標です。このツールは、SQLite の公式プロジェクトとは関係ありません。

制作: [門王](https://monou.jp)
