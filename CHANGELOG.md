# 変更履歴

このプロジェクトの主な変更を記録します。書き方は [Keep a Changelog](https://keepachangelog.com/ja/1.1.0/)、版の付け方は [セマンティック バージョニング](https://semver.org/lang/ja/) に従います。

## [Unreleased]

## [1.1.0] - 2026-12-25

### 追加

- `diff --format markdown`: 違いを Markdown の表で出す（GitHub の PR やジョブの概要に貼れる）
- `diff --format json`（`--json` と同じ）。JSON に改名の候補（`rename_hints`）を追加
- GitHub Action（`action.yml`）: CI で構造のずれを調べ、ジョブの概要に表を出す
- 見本に、値が変わってしまう構造の例（`schema_risky.sql`）と、残す表の例を追加
- スクリーンショットを見本から作り直すスクリプト（`scripts/make_screenshots.py`）
- タグを push するとリリースを作るワークフロー、Dependabot の設定

### 修正

- Windows のネットワークの場所（`\\server\share\app.db` や、ネットワークドライブ）にある DB を開けなかった
- `.sql` に終わらない SQL（再帰の SELECT など）があると、止まらなかった。60 秒で止めるようにした
- フォルダを指定したときのエラーを、わかりやすくした
- README などのリンクが、実際のリポジトリ（`monou-jp/SqliteSchemaDiff`）を指していなかった

## 1.0.0 - 2026-12-25（GitHub では公開していない版）

### 追加

- 構造の比較（表・列・制約・外部キー・索引・ビュー・トリガー）
- 更新用の SQL の作成、写しでの確認、控えを取っての更新
- 改名の候補の表示、構造だけの書き出し

[Unreleased]: https://github.com/monou-jp/SqliteSchemaDiff/compare/v1.1.0...HEAD
[1.1.0]: https://github.com/monou-jp/SqliteSchemaDiff/releases/tag/v1.1.0
