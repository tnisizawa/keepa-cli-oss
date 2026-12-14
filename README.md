# keepa-cli

keepa-cli は、Keepa API を使って Amazon 商品の価格や売れ筋ランキングを調べる非公式のコマンドラインツールです。商品検索、ディール検索、出品者情報の取得、商品の追跡にも対応しています。

利用には Python 3.10 以上と、ご自身の Keepa API 契約・アクセスキーが必要です。

## セットアップ

リポジトリを取得します。

```bash
git clone https://github.com/tnisizawa/keepa-cli-oss.git
cd keepa-cli-oss
```

リポジトリのルートディレクトリで依存ライブラリをインストールし、設定ファイルを作成します。

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Bash では `Copy-Item .env.example .env` の代わりに `cp .env.example .env` を実行します。

`.env` の `KEEPA_API_KEY` にアクセスキーを設定します。環境変数 `KEEPA_API_KEY` を設定した場合はそちらが優先されます。次のコマンドでトークン残量が表示されれば接続できています。この確認はトークンを消費しません。

```text
python -m keepa_cli token
```

### パッケージとしてインストールする場合

`pyproject.toml` を同梱しているので、パッケージとしてインストールすると `keepa-cli` コマンドが使えます（リポジトリのルートで実行してください）。

```bash
pip install -e .                                                # 開発用（このリポジトリをそのまま使う）
pipx install git+https://github.com/tnisizawa/keepa-cli-oss.git # どこからでも実行したい場合
```

インストール後は、以降の例の `python -m keepa_cli` を `keepa-cli` に読み替えられます。サブコマンドとオプションは同じです。

```text
keepa-cli token
keepa-cli get B00XXXXXXX --rating
```

`pip install -e .` を使わない場合は、これまでどおり `python -m keepa_cli ...` で実行できます（リポジトリのルートで実行）。

## コマンド一覧

| コマンド | 内容 | トークン |
| --- | --- | --- |
| `get` | ASIN の価格・ランキング統計 | 1/ASIN（`--rating` で最大+1） |
| `token` | トークン残量の確認 | 0 |
| `find` | Product Finder（条件で ASIN 検索） | 10 + 返却件数÷100 |
| `categories` | カテゴリIDの名前・親・子・商品数 | 1/リクエスト（10件まで） |
| `search` | キーワードで商品検索（最大20件） | 10（`--rating` で最大+5） |
| `search-categories` | カテゴリ名で検索（最大50件） | 1 |
| `bestsellers` | カテゴリ別の売れ筋ランキング | 50 |
| `deals` | 値下げ・ディール検索（150件/ページ） | 5/リクエスト |
| `lightning` | タイムセール | 1（ASIN指定）/ 500（全件） |
| `seller` | 出品者情報（100件まで一括） | 1/件（`--storefront` で+9） |
| `sellers` | Seller Finder（条件で出品者検索） | 10 + 返却件数÷100 |
| `topsellers` | 高評価セラーの一覧 | 50 |
| `graph` | 価格推移グラフをPNGで保存 | 1/画像（同一リクエストは90分0） |
| `tracking add` | 追跡を追加（3,000件まで一括） | 1/件 |
| `tracking list/get/remove/remove-all/notifications/lists/webhook` | 追跡の取得・削除・通知 | 0 |

共通オプション: `--domain {1,2,3,4,5,6,8,9,10,11,12}`（Amazonロケール、既定 5=co.jp）、`--json`（機械可読出力）、`-v`（進行ログ）。ASIN は `get` を省略して直接渡せる（例: `python -m keepa_cli B00XXXXXXX`）。

## 使い方

### 商品・カテゴリ

```bash
# ASIN の統計（get は省略可）
python -m keepa_cli get B00XXXXXXX B00YYYYYYY --rating --stats 90

# 出品者ページも取得して FBA/FBM/Warehouse/BuyBox を出す
python -m keepa_cli get B00XXXXXXX --offers 20

# キーワード検索（--asins-only で ASIN だけ、--update 0 で常に最新）
python -m keepa_cli search "wireless mouse"
python -m keepa_cli search "wireless mouse" --asins-only --limit 10

# カテゴリ名で検索（キーワードは各3文字以上）
python -m keepa_cli search-categories camera

# カテゴリIDの参照（--root で全ルート、--parents で祖先も）
python -m keepa_cli categories 2127212051 --parents

# Product Finder（条件に合うASINを探す）
python -m keepa_cli find --selection '{"rootCategory": 2127212051, "monthlySold_gte": 100, "sort": [["monthlySold", "desc"]]}'
```

取得項目: 月間販売数（Amazonの「先月N点以上購入」。値がない商品は「なし」）と新品出品者1人あたりの目安、ランキング降下回数（30/90/180/365日）、Amazon価格・新品/FBA/FBM/Warehouse/BuyBox/中古最安、出品者数、レビュー数・評価、期間平均価格（指定期間と30/90/180/365日）、出品開始日・最終更新日、Amazon出品有無。

`--rating` だけでも既存の評価・レビュー数を取得できる。最新の出品情報や FBA / FBM / Warehouse / BuyBox の取得には `--offers 20` などを指定する。
出品情報の更新に失敗した場合は、この4項目の現在価格を「-」（JSON では `null`）にして部分成功とする。更新成功で出品ゼロの場合は正常終了する。

`--stats 7` のように指定すると、直近7日間の加重平均を表示する。JSON では `stats_days` が日数（既定365）、各商品の `avg` が指定期間の平均。固定期間の `avg30` なども従来どおり返す。

### 売れ筋・ディール・タイムセール

```bash
# 売れ筋ランキング（カテゴリID または 商品グループ名）
python -m keepa_cli bestsellers 281052 --limit 50
python -m keepa_cli bestsellers Beauty --range 90
python -m keepa_cli bestsellers 281052 --month 6 --year 2024   # 過去36ヶ月の月別
python -m keepa_cli bestsellers 281052 --sublist               # サブカテゴリのランキング基準

# ディール検索（selection は Keepa の queryJSON。priceTypes は必須で1つだけ）
python -m keepa_cli deals --selection '{"priceTypes": [0], "dateRange": 0, "deltaPercentRange": [20, 100], "isRangeEnabled": true}'
python -m keepa_cli deals --selection deal.json --page 1

# タイムセール（ASIN指定は1トークン）
python -m keepa_cli lightning B00M0QVG3W --domain 1
python -m keepa_cli lightning --all --yes --state AVAILABLE     # 全件は最大500トークン
```

- `deals` は1回150件まで。`--page` を進めると最大10,000件（page 0〜66）
- `bestsellers` の `--range` は 0/30/90/180。`--month/--year` と `--range`、`--sublist` と `--range/--month` は併用不可（Keepa の仕様）
- `lightning --all` は `--yes` が無いと実行しない（500トークンの事故防止）

### 出品者

```bash
# 出品者情報（カンマ区切りで最大100件）
python -m keepa_cli seller A2L77EE7U53NWQ,A3EX3RPFGJNC29

# 出品中のASIN一覧も取得（+9トークン、1件のみ）
python -m keepa_cli seller A2L77EE7U53NWQ --storefront --limit 50

# 条件で出品者検索（フィルターが1つ以上必要。sort は3件まで）
python -m keepa_cli sellers --selection '{"addressCountry": ["cn"], "currentRatingCount_gte": 1000, "activeOnly": true, "sort": [["currentRatingCount", "desc"]]}'

# 高評価セラーの一覧（評価数の多い順、最大100,000件）
python -m keepa_cli topsellers --limit 100
```

### 価格推移グラフ

```bash
# 価格推移PNGを保存（-o 省略時は <ASIN>-graph.png）
python -m keepa_cli graph B00M0QVG3W --range 90 -o chart.png
python -m keepa_cli graph B00M0QVG3W --types 16,17:8888dd --width 800 --height 300
python -m keepa_cli graph B00M0QVG3W --subranks 1 --monthlysold --range 365
```

- `--types` は csv type をカンマ区切り（色は `:RRGGBB`）。価格系（0〜10,15,18〜30,32,33）と件数・評価系（11〜14,16,17,34,35）は同じ画像に混ぜられない
- `--types` と `--subranks/--monthlysold` は併用不可（グラフの種類が違う）
- 画像 API は PNG を返し、トークン残量は含まれない。同じリクエストは90分キャッシュされ0トークン
- グラフ画像は CLI でローカルに保存できます。API キーを含む Keepa のリクエスト URL は公開ページに貼らないでください。

### 追跡（Tracking API）

```bash
# Amazon 価格が ¥4,999 以下になったら通知（ttl 0 = 無期限、更新1時間ごと）
python -m keepa_cli tracking add B00M0QVG3W --price 4999 --csv-type 0 --meta "値下げ待ち"

# JSON で細かく指定（Tracking Creation Object。@ファイルも可）
python -m keepa_cli tracking add --tracking-json '{"asin": "B00M0QVG3W", "mainDomainId": 1, "thresholdValues": [{"thresholdValue": 4999, "domain": 1, "csvType": 0, "isDrop": true}], "notifyIf": [{"domain": 1, "csvType": 0, "notifyIfType": 1}]}'

# 一覧・個別取得・削除（0トークン）
python -m keepa_cli tracking list
python -m keepa_cli tracking list --asins-only
python -m keepa_cli tracking get B00M0QVG3W
python -m keepa_cli tracking remove B00M0QVG3W
python -m keepa_cli tracking remove-all --yes

# 通知（--since は ISO 8601 か Keepa Time minutes。取得すると既読になる）
python -m keepa_cli tracking notifications --since 2026-12-01
python -m keepa_cli tracking notifications --since 2026-12-01 --read-only --json

# named list と webhook
python -m keepa_cli tracking add B00M0QVG3W --price 4999 --list watchlist
python -m keepa_cli tracking lists
python -m keepa_cli tracking webhook https://example.com/keepa/notify
```

- 追跡は1件ごとにトークンの回復速度（`refillRate`）を下げる（Regular 0.9/更新/ロケール、Marketplace 9/更新/ロケール）。増やしすぎると API 全体が使えなくなる
- 通知は取得（または webhook 配信）で既読になり、作成から24時間で消える
- named list は64文字まで。`remove-all --list NAME` でそのリストを削除できる

## 出力

- 既定は日本語の人が読む形式。`--json` で JSON（価格は換算済みの数値、日時は ISO 8601 UTC）
- 価格は「そのロケールの最小通貨単位」の整数で返る。日本（domain 5）は 1=1円、米国・欧州などは 1=1セントなので100で割って表示する
- Keepa の `-1`（データなし）/ `-2`（対象外）は `null`（表示は `-`）として扱う
- 表示件数は `--limit`（0 で全部）。既定は search 20 / bestsellers 100 / seller 100 / topsellers 100 / deals・sellers・lightning は全部

## トークンについて

| 操作 | 消費トークン |
| --- | --- |
| `token` | 0 |
| `get` | 1/ASIN（`--rating` で最大+1/ASIN） |
| `get --offers N` | 原則6/取得ページ（各10件まで）。出品ゼロなら5、更新失敗なら通常1 |
| `find` | 10 + 返却件数÷100（切り上げ） |
| `categories` | 1/リクエスト（10カテゴリまで） |
| `search` | 10（`--rating` で最大+5） |
| `search-categories` | 1 |
| `bestsellers` | 50 |
| `deals` | 5/リクエスト |
| `lightning` | 1（ASIN指定）/ 500（全件） |
| `seller` | 1/件（`--storefront` で+9） |
| `sellers` | 10 + 返却件数÷100 |
| `topsellers` | 50 |
| `graph` | 1/画像（同一リクエストは90分0） |
| `tracking add` | 1/件（その他の tracking は0） |

- ASIN は大文字に揃えて重複を除き、先頭から最大20件ずつ取得する。存在しない ASIN も通常1トークンを消費する（`get` は末尾に「Keepa から返らなかったASIN」を表示）。
- バッチごとの必要量（`--offers` は指定件数に基づく上限）に足りなければ、補充後に残量を再確認する。HTTP 429 は残量確認後に最大2回再試行する。補充待ちは初回と再試行の合計で1バッチ最大300秒。足りなければ送信を中断する。
- 読み取りタイムアウトやサーバーエラーなどで処理結果が不明な場合、消費を伴うリクエストは自動再送しない。手動の再実行でも重複消費の可能性がある。再実行前に `token` で残量を確認する。
- Keepa は残高が負になってもリクエストを実行する。高コストな操作（`bestsellers` 50、`topsellers` 50、`lightning --all` 500）は残量を確認してから使う

## 終了コードと取得漏れ

| 終了コード | 意味 |
| --- | --- |
| 0 | 正常終了 |
| 1 | `get` の部分成功。取得済みの商品と問題の両方がある |
| 2 | 全件未取得、引数エラー、API 接続失敗など |

Keepa のエラー応答（HTTP 400 / 402 / 405 / 429 / 500 と `error` オブジェクト）は `KeepaAPIError` に変換し、メッセージ・詳細・トークン残量を stderr に出す（API キーは出さない）。

以前は取得漏れがあっても0を返していた。自動処理では終了コード1でも標準出力を保存し、全件を再取得しないこと。
`get --json` は商品取得中にエラーがあっても、取得済みの `items` を残す。`asin_count` は重複を含む入力件数、`returned_count` は有効な商品数。`tokens_left` は応答から確認できない場合に `null` となる。

| JSON 項目 | 内容 |
| --- | --- |
| `missing_asins` | 正常に応答を受けたが商品が返らなかった ASIN |
| `invalid_asins` | 無効商品（`productType=4`）。商品数には含めない |
| `offers_failed_asins` | 商品情報は取得したが、出品情報の更新を確認できなかった ASIN |
| `unconfirmed_asins` | 送信後に結果を確認できなかった ASIN。再実行前に消費状況を確認する |
| `unprocessed_asins` | 残量不足や先行バッチの失敗で処理しなかった ASIN |
| `errors` | 通信や応答のエラー。商品と同時に返ったエラーも含む |

引数の誤り（domain の範囲外、priceTypes の欠落、month と year の片方だけ、など）も終了コード 2 で、理由を日本語で出す。

通信が応答の読み取り途中で切れた場合は、リクエストが処理された可能性があるため自動再送せず、その旨と「再実行前に `token` で残量を確認」を表示する（接続拒否・名前解決失敗など、送信前に失敗したと分かるものだけ2秒後に再試行）。

## 構成

| パス | 役割 |
| --- | --- |
| `keepa_cli/client.py` | Keepa API クライアント（`fetch_products` / `fetch_product_report` / `product_finder` / `fetch_categories` / `product_search` / `category_search` / `best_sellers` / `browsing_deals` / `lightning_deals` / `seller_info` / `seller_finder` / `most_rated_sellers` / `graph_image` / `tracking_*` / `KeepaAPIError` / Keepa時間変換） |
| `keepa_cli/cli.py` | argparse・表示整形（全14コマンド） |
| `tests/` | ユニットテストと実 API テスト |
| `pyproject.toml` | パッケージ定義（`keepa-cli` コマンドとバージョン） |
| `.github/workflows/test.yml` | GitHub Actions のユニットテスト（Python 3.10 / 3.12） |

## テスト

通常のテストは API キーや外部通信なしで実行できます。実 API テストは既定でスキップされます。GitHub Actions でも、main への push と Pull Request ごとに同じテストを実行しています。

```text
python -m unittest discover -s tests
```

実 API テストには API キーと開始時点で160トークン以上の残量が必要です。実行するとトークンを消費します。

```powershell
$env:KEEPA_LIVE_TESTS = '1'
python -m unittest discover -s tests -p test_live_keepa.py -v
Remove-Item Env:KEEPA_LIVE_TESTS
```

Bash では `KEEPA_LIVE_TESTS=1 python -m unittest discover -s tests -p test_live_keepa.py -v` を実行します。

## 開発・リリース

変更の進め方とリリース手順は [CONTRIBUTING.md](CONTRIBUTING.md) にまとめています。

## ライセンス

この CLI のソースコードと付属文書は [MIT License](LICENSE) で公開しています。Keepa API の利用条件は [Keepa の規約](https://keepa.com/terms) を参照してください。

[Keepa API の公式ドキュメント](https://keepa.com/api-docs/)
