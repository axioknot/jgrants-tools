# jgrants-tools

jGrants 補助金情報取得API（デジタル庁）で、国・自治体の補助金の公開情報を取得して集計し、可視化HTMLと通知文を作る道具です。Python の標準ライブラリだけで動きます。

## ファイル

- `jgrants_collect.py`：補助金の一覧と、受付中の補助金の詳細を取得して、JSONで保存します。一覧の取得にはキーワードが必須のため、汎用語とテーマ語を合わせた51語の語彙リストで引き、IDで重複を除きます。詳細の添付ファイルは、ファイル名だけを残し、Base64の本文は保存しません
- `jgrants_aggregate.py`：保存したJSONから集計CSVを作ります。並びは状態ごとで、受付中は締切が近い順です。締切は、詳細に募集回ごとの期間（workflow）が含まれるものは、その期間から現在受付中の回（無ければ次に始まる回、どちらも無ければ最後の回）のものを採用し、含まれないものは一覧の日付を使います
- `jgrants_report.py`：集計CSVから、締切まで30日以内の補助金（最大20件）の一覧表と、受付中の残り日数の分布を棒グラフにしたHTMLと、受付中の件数と締切が近い上位5件を書いた通知文を作ります。環境変数 `DISCORD_WEBHOOK_URL` が設定されていれば、通知文を Discord にも送ります

## 使い方

```sh
# 1. 補助金の情報を取得する（保存先のディレクトリに subsidies_YYYYMMDD.json などができます）
python3 jgrants_collect.py data/

# 2. 集計する（data/ 内の最新の subsidies_YYYYMMDD.json を読みます）
python3 jgrants_aggregate.py data/ jgrants_summary.csv

# 3. 可視化と通知文を作る
python3 jgrants_report.py jgrants_summary.csv jgrants_report.html jgrants_notify.txt
```

API の利用申請と認証は不要です。呼び出しは、公式の上限（10回/1秒）に対して約3回/秒以下に抑えています。キーワードを絞って取得する場合は、`python3 jgrants_collect.py data/ --keywords 省エネ,DX` のように指定できます。

## 集計の読み方

- 状態（受付中・募集開始前・受付終了・不明）は、収集時に検索条件 acceptance=1 で受付中と確定した補助金に付けた記録を正とし、それ以外は募集期間の日付から判定します
- 締切は、詳細に募集回ごとの期間（workflow）が含まれる補助金については、一覧の日付ではなく、その期間から現在受付中の回（無ければ次に始まる回、どちらも無ければ最後の回）のものを採用します。一覧の日付は公募の1回分しか表さないためです。募集回の期間が含まれないものは、一覧の日付を使います
- 残り日数は、日本時間の日付で数えます
- 補助上限額が0のものは、レポートでは「—」と表示します

## データの出典

出典：J グランツ

jGrants（政府公式の補助金申請システム）の Web-API を使います（https://developers.digital.go.jp/documents/jgrants/api/）。集計CSV・HTML・通知文は、取得した情報を編集・加工して作成したものです。HTML には出典と加工の明示を、通知文には出典を、それぞれ末尾に記載しています。内容は日本国政府及び自治体によって保証されたものではありません。

利用条件は、jGrants Web-API 利用規約（デジタル庁）に従います。本APIはベータ版で、予告なく停止・中断があり得ます。

## ライセンス

MIT License です。詳しくは LICENSE を見てください。
