# 開発に参加する

不具合の報告・改善の提案・プルリクエストを歓迎します。

## 方針

- 1ファイル・標準ライブラリだけ・Python 3.6 で動くことを保ちます（f 文字列などは使いません）
- SQLite の古い版でも使えるよう、`ALTER TABLE ... DROP COLUMN` や `RENAME COLUMN` は使わず、表を作り直します
- 消す・値を変える処理は、利用者が指定したときだけ行います
- 画面に出す文は、やさしい日本語で書きます

## 準備とテスト

```sh
git clone https://github.com/monou-jp/SqliteSchemaDiff
cd SqliteSchemaDiff
python -m unittest discover -s tests
SCHEMA_DIFF_RANDOM=2000 python -m unittest tests.test_sqlite_schema_diff.RandomTest   # でたらめな構造での試験を増やす
```

## 画面の出力を変えたとき

README と docs の画像は、見本から作り直せます（Chrome か Edge と、インターネットへの接続が必要です）。

```sh
python scripts/make_screenshots.py
```

## プルリクエストの前に

- テストを足し、`python -m unittest discover -s tests` が通ることを確かめる
- 必要なら README.md・docs/index.html・CHANGELOG.md（`[Unreleased]`）も直す

## リリースの手順（管理者向け）

1. `sqlite_schema_diff.py` の `__version__` と CHANGELOG.md を更新する
2. `git tag v1.2.3 && git push origin v1.2.3`
3. `release` ワークフローが、テスト・パッケージの作成・GitHub のリリースを行う
   （PyPI にも出すときは、PyPI の Trusted Publisher を設定し、リポジトリの変数 `PYPI_PUBLISH` を `true` にする）
