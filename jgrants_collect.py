#!/usr/bin/env python3
"""jGrants 補助金情報取得API（デジタル庁）で、国・自治体の補助金の
基本情報を取得し、生JSONのまま保存する。あわせて、詳細情報（V2）を
取得し、締切判定（workflow の回ごとの募集期間）に使う。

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

詳細V2は1件あたりの応答が遅く、全件取得すると収集の大半の時間を
占めるため、取得対象を絞る:
  - 新規に追加された補助金（前回スナップショットの一覧に無いもの）
  - 受付中（状態・締切が変わりうる）
  - 募集開始前（一覧の受付開始日時が未来のもの）
それ以外（受付終了など）で前回の詳細があるものは、前回スナップ
ショットの詳細をそのまま引き継ぐ（詳細は蓄積され、受付終了後に
詳細が消えることはない）。前回スナップショット自体が無い初回は、
従来どおり受付中＋募集開始前のみ取得する。

詳細取得が失敗した場合（429・5xx・通信エラーは間隔を空けて
再試行する）は、その1件を落とさず前回の詳細で代替して収集を
続ける。全件失敗のような系統的な障害のときだけ異常終了する。
（一覧取得の失敗は従来どおり異常終了する。）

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
import glob
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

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


def parse_iso(v):
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


def plan_detail_fetch(items, accepting_ids, prev_ids, prev_details, now):
    """詳細V2の取得対象と、前回スナップショットから引き継ぐ対象を決める。

    取得対象: 受付中／募集開始前（一覧の受付開始日時が未来）／新規
    （前回スナップショットの一覧に無い）。prev_ids が None（前回
    スナップショットが無い初回）は新規判定をせず、受付中＋募集
    開始前のみ取得する。それ以外で前回の詳細があるものは引き継ぐ。
    戻り値: (取得するIDのリスト, 引き継ぐ {id: 詳細})
    """
    fetch = []
    carry = {}
    for rid, r in items.items():
        start = parse_iso(r.get("acceptance_start_datetime"))
        upcoming = bool(start and start > now)
        is_new = prev_ids is not None and rid not in prev_ids
        if rid in accepting_ids or upcoming or is_new:
            fetch.append(rid)
        elif rid in prev_details:
            carry[rid] = prev_details[rid]
    return fetch, carry


def load_prev_snapshot(out_dir, stamp):
    """前回スナップショット（一覧のID集合と詳細）を読み込む。

    一覧は出力先にある最新の subsidies_*.json（今回上書きする前の
    もの。当日分の再実行では当日分が前回になる）。詳細は一覧と
    同じ日付のものを優先し、無ければ最新の details_*.json を使う。
    前回が無ければ (None, {}) を返す。
    """
    files = sorted(glob.glob(os.path.join(out_dir, "subsidies_*.json")))
    if not files:
        return None, {}
    prev_list_path = files[-1]
    with open(prev_list_path, encoding="utf-8") as f:
        prev_items = json.load(f)
    prev_ids = {r.get("id") for r in prev_items if r.get("id")}
    m = re.search(r"(\d{8})", os.path.basename(prev_list_path))
    prev_stamp = m.group(1) if m else stamp
    detail_path = os.path.join(out_dir, f"details_{prev_stamp}.json")
    if not os.path.exists(detail_path):
        d_files = sorted(glob.glob(os.path.join(out_dir, "details_*.json")))
        detail_path = d_files[-1] if d_files else None
    prev_details = {}
    if detail_path and os.path.exists(detail_path):
        with open(detail_path, encoding="utf-8") as f:
            prev_details = json.load(f)
    return prev_ids, prev_details


def fetch_detail(rid):
    """詳細V2を1件取得する。

    429・5xx・通信エラーは間隔を空けて最大3回まで試行し、それでも
    失敗したら None を返す（呼び出し側で前回の詳細へ代替する）。
    それ以外の HTTP エラーは1回で None を返す。
    """
    url = DETAIL_V2 + urllib.parse.quote(rid)
    for attempt in range(3):
        try:
            return fetch_json(url)
        except urllib.error.HTTPError as e:
            retryable = e.code == 429 or e.code >= 500
            if retryable and attempt < 2:
                wait = 30 * (attempt + 1)
                print(f"HTTP {e.code} detail id={rid}: retry in {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            print(f"HTTP {e.code} detail id={rid}: give up, fall back", file=sys.stderr)
            return None
        except urllib.error.URLError as e:
            if attempt < 2:
                wait = 30 * (attempt + 1)
                print(f"URLError detail id={rid}: {e.reason}; retry in {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            print(f"URLError detail id={rid}: give up, fall back", file=sys.stderr)
            return None
    return None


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
    t_start = time.time()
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
    search_secs = time.time() - t_start

    # 上書きする前に前回スナップショットを読み、詳細の取得対象を決める
    prev_ids, prev_details = load_prev_snapshot(out_dir, stamp)
    fetch_ids, carry = plan_detail_fetch(items, accepting_ids, prev_ids, prev_details,
                                         datetime.now(timezone.utc))
    print(f"prev snapshot: {'none' if prev_ids is None else len(prev_ids)} ids, "
          f"{len(prev_details)} details; detail fetch: {len(fetch_ids)}, carry over: {len(carry)}")

    list_path = os.path.join(out_dir, f"subsidies_{stamp}.json")
    with open(list_path, "w", encoding="utf-8") as f:
        json.dump(list(items.values()), f, ensure_ascii=False)
    print(f"saved: {list_path}")

    t_detail = time.time()
    details = dict(carry)
    fetched = 0
    failed_fallback = 0
    failed_no_prev = 0
    ids = sorted(fetch_ids)
    for i, rid in enumerate(ids):
        data = fetch_detail(rid)
        result = (data or {}).get("result", [])
        if result:
            details[rid] = strip_attachments(dict(result[0]))
            fetched += 1
        elif rid in prev_details:
            details[rid] = prev_details[rid]
            failed_fallback += 1
        else:
            failed_no_prev += 1
        if (i + 1) % 50 == 0:
            print(f"details: {i + 1}/{len(ids)}")
        time.sleep(SLEEP)
    detail_secs = time.time() - t_detail
    if ids and fetched == 0 and failed_fallback == 0:
        print(f"ERROR: all {len(ids)} detail fetches failed; aborting without saving details",
              file=sys.stderr)
        sys.exit(1)
    detail_path = os.path.join(out_dir, f"details_{stamp}.json")
    with open(detail_path, "w", encoding="utf-8") as f:
        json.dump(details, f, ensure_ascii=False)
    print(f"saved: {detail_path} ({len(details)} details: fetched {fetched}, carried {len(carry)}, "
          f"failed->prev {failed_fallback}, failed-no-prev {failed_no_prev})")

    rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "keywords": len(keywords),
           "unique_subsidies": len(items), "accepting": len(accepting_ids),
           "details": len(details), "details_fetched": fetched,
           "details_carried": len(carry), "details_failed_fallback": failed_fallback,
           "details_failed_no_prev": failed_no_prev,
           "search_secs": round(search_secs, 1), "detail_secs": round(detail_secs, 1),
           "total_secs": round(time.time() - t_start, 1),
           "list_file": os.path.basename(list_path),
           "detail_file": os.path.basename(detail_path), "per_keyword": per_keyword}
    with open(os.path.join(out_dir, "runs.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"total: {len(items)} subsidies, {len(accepting_ids)} accepting, {len(details)} details "
          f"(fetched {fetched}, carried {len(carry)}, failed->prev {failed_fallback}, "
          f"failed-no-prev {failed_no_prev}), "
          f"search {search_secs:.0f}s + details {detail_secs:.0f}s")


if __name__ == "__main__":
    main()
