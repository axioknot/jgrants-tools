#!/usr/bin/env python3
"""jGrants 補助金情報取得API（デジタル庁）で、国・自治体の補助金の
基本情報を取得し、生JSONのまま保存する。あわせて、受付中の補助金に
ついては詳細情報（V2）も取得する。

仕様は公式ドキュメントに基づく:
  仕様公開場所: https://developers.digital.go.jp/documents/jgrants/api/
  一覧取得: GET https://api.jgrants-portal.go.jp/exp/v1/public/subsidies
    keyword（必須・2文字以上）, industry, target_area_search,
    target_number_of_employees, use_purpose,
    sort（acceptance_end_datetime 等）, order（ASC/DESC）,
    acceptance（0=全て, 1=受付中のみ）
  詳細取得V2: GET https://api.jgrants-portal.go.jp/exp/v2/public/subsidies/id/{id}
  利用申請なし・認証なし。呼び出し上限は10回/1秒（公式API利用概要）。
  本スクリプトは余裕を見て約3回/秒以下に抑える。

一覧取得はキーワード必須の設計で、キーワードによって取りこぼしが
出るため、汎用語＋テーマ語の語彙リストで引き、IDで重複を除く。
受付中の判定は、サーバー側の acceptance=1 の和集合を正とする。

詳細の添付ファイル（公募要領等）は Base64 の data を除いて保存する
（ファイル名のみ残す。第三者が権利を持つ場合があるため、利用規約
第5条2項にも留意し、本文データは蓄積しない）。

利用条件: jGrants Web-API 利用規約（デジタル庁）。
  第5条: サービス提供時は出典（「出典：J グランツ」）を記載し、
  編集・加工した場合はその旨を別に記載すること。国が作成したかの
  ような公表は禁止。短時間の大量アクセスは禁止事項。
  本機能はベータ版で、予告なく停止・中断があり得る。

使い方:
  python3 jgrants_collect.py 出力先ディレクトリ [--keywords 語1,語2,...]
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://api.jgrants-portal.go.jp/exp/v1/public/subsidies"
DETAIL_V2 = "https://api.jgrants-portal.go.jp/exp/v2/public/subsidies/id/"
UA = "jgrants-tools/0.1 (public data accumulation; contact: accounts@axioknot.com)"
SLEEP = 0.35

# 一覧取得はキーワード必須のため、取りこぼしを減らす語彙リスト。
# 汎用語（制度の呼び名）＋テーマ語（対象・目的の言葉）で構成する。
DEFAULT_KEYWORDS = [
    # 汎用語
    "補助金", "助成金", "給付金", "交付金", "支援金", "奨励金", "補助", "助成",
    # テーマ語
    "省エネ", "脱炭素", "カーボンニュートラル", "DX", "IT導入", "デジタル",
    "設備投資", "設備", "創業", "起業", "事業承継", "承継", "販路", "海外展開",
    "輸出", "観光", "インバウンド", "農業", "林業", "水産業", "畜産",
    "製造", "ものづくり", "建設", "運輸", "物流", "医療", "介護", "保育",
    "子育て", "雇用", "人材", "研修", "研究開発", "実証", "空き家", "移住",
    "テレワーク", "商店街", "小規模", "中小企業", "省力化", "生産性",
]

ATTACHMENT_KEYS = ("application_guidelines", "outline_of_grant", "application_form")


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode("utf-8"))


def search(keyword, acceptance):
    params = {"keyword": keyword, "acceptance": acceptance,
              "sort": "acceptance_end_datetime", "order": "ASC"}
    url = BASE + "?" + urllib.parse.urlencode(params)
    data = fetch_json(url)
    return data.get("result", []) or []


def strip_attachments(detail):
    """詳細レコードから添付ファイルの Base64 本文を取り除く（名前は残す）。

    添付は単体オブジェクトの場合と、配列の場合がある（V2は配列）。
    """
    for key in ATTACHMENT_KEYS:
        att = detail.get(key)
        if isinstance(att, dict):
            att = [att]
        if isinstance(att, list):
            cleaned = []
            for item in att:
                if isinstance(item, dict) and "data" in item:
                    item = dict(item)
                    item["data"] = ""
                    item["_data_stripped"] = True
                cleaned.append(item)
            detail[key] = cleaned
    return detail


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        sys.exit(2)
    out_dir = args[0]

    def opt(name, default=None):
        if name in args:
            return args[args.index(name) + 1]
        return default

    kw_arg = opt("--keywords")
    keywords = [k.strip() for k in kw_arg.split(",") if k.strip()] if kw_arg else DEFAULT_KEYWORDS

    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d")
    items = {}
    accepting_ids = set()
    per_keyword = []
    for kw in keywords:
        for acceptance in (0, 1):
            try:
                results = search(kw, acceptance)
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "ignore")[:300]
                print(f"HTTP {e.code} keyword={kw} acceptance={acceptance}: {body}", file=sys.stderr)
                sys.exit(1)
            per_keyword.append({"keyword": kw, "acceptance": acceptance, "count": len(results)})
            for r in results:
                rid = r.get("id")
                if not rid:
                    continue
                if rid not in items:
                    items[rid] = dict(r)
                    items[rid]["_matched_keywords"] = []
                    items[rid]["_accepting"] = False
                if kw not in items[rid]["_matched_keywords"]:
                    items[rid]["_matched_keywords"].append(kw)
                if acceptance == 1:
                    items[rid]["_accepting"] = True
                    accepting_ids.add(rid)
            time.sleep(SLEEP)
    print(f"keywords: {len(keywords)}, unique subsidies: {len(items)}, accepting: {len(accepting_ids)}")

    list_path = os.path.join(out_dir, f"subsidies_{stamp}.json")
    with open(list_path, "w", encoding="utf-8") as f:
        json.dump(list(items.values()), f, ensure_ascii=False)
    print(f"saved: {list_path}")

    details = {}
    ids = sorted(accepting_ids)
    for i, rid in enumerate(ids):
        try:
            data = fetch_json(DETAIL_V2 + urllib.parse.quote(rid))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")[:300]
            print(f"HTTP {e.code} detail id={rid}: {body}", file=sys.stderr)
            sys.exit(1)
        result = data.get("result", [])
        if result:
            details[rid] = strip_attachments(dict(result[0]))
        if (i + 1) % 50 == 0:
            print(f"details: {i + 1}/{len(ids)}")
        time.sleep(SLEEP)
    detail_path = os.path.join(out_dir, f"details_{stamp}.json")
    with open(detail_path, "w", encoding="utf-8") as f:
        json.dump(details, f, ensure_ascii=False)
    print(f"saved: {detail_path} ({len(details)} details)")

    rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "keywords": len(keywords),
           "unique_subsidies": len(items), "accepting": len(accepting_ids),
           "details": len(details), "list_file": os.path.basename(list_path),
           "detail_file": os.path.basename(detail_path), "per_keyword": per_keyword}
    with open(os.path.join(out_dir, "runs.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"total: {len(items)} subsidies, {len(accepting_ids)} accepting, {len(details)} details")


if __name__ == "__main__":
    main()
