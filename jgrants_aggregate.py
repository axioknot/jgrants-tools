#!/usr/bin/env python3
"""jGrants の生JSON（補助金一覧＋受付中の詳細）から、締切が近い順を
軸にした集計CSVを作る。

入力ディレクトリ内の最新の subsidies_YYYYMMDD.json を読み、同日の
details_YYYYMMDD.json があれば詳細（業種・利用目的・補助率・詳細
ページURL）を結合する。

状態（status）は、収集時にサーバー側の acceptance=1 で確定した
受付中フラグを正とし、それ以外は募集期間の日付から判定する。
日付は UTC の ISO 形式で返るため、日本時間（JST）の日付に直して
残り日数を数える。

並び: 受付中（締切が近い順、締切なしは最後）→ 募集開始前（開始が
近い順）→ 受付終了（締切が新しい順）。

使い方: python3 jgrants_aggregate.py 入力ディレクトリ 出力.csv
出典：J グランツ
"""
import csv
import glob
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))


def parse_dt(v):
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


def jst_date(dt):
    return dt.astimezone(JST).date() if dt else None


def main(src_dir, dst):
    files = sorted(glob.glob(os.path.join(src_dir, "subsidies_*.json")))
    if not files:
        print("no subsidies_*.json found", file=sys.stderr)
        sys.exit(1)
    list_path = files[-1]
    m = re.search(r"(\d{8})", os.path.basename(list_path))
    stamp = m.group(1) if m else ""
    with open(list_path, encoding="utf-8") as f:
        items = json.load(f)
    details = {}
    detail_path = os.path.join(src_dir, f"details_{stamp}.json")
    if os.path.exists(detail_path):
        with open(detail_path, encoding="utf-8") as f:
            details = json.load(f)

    today = datetime.now(JST).date()
    now_dt = datetime.now(timezone.utc)
    rows = []
    for r in items:
        start_dt = parse_dt(r.get("acceptance_start_datetime"))
        end_dt = parse_dt(r.get("acceptance_end_datetime"))
        d = details.get(r.get("id"), {})
        round_name = ""
        # 詳細V2の workflow は「回・区分」ごとの募集期間の配列。
        # 一覧側の日付は1回分しか表さないため、現在受付中の回の締切
        # （無ければ次に始まる回）を実効の募集期間として採用する。
        if d.get("workflow"):
            rounds = []
            for wf in d["workflow"]:
                s = parse_dt(wf.get("acceptance_start_datetime"))
                e = parse_dt(wf.get("acceptance_end_datetime"))
                if s or e:
                    rounds.append((s, e, wf.get("fiscal_year_round", "")))
            far = datetime.max.replace(tzinfo=timezone.utc)
            open_rounds = [x for x in rounds
                           if (x[0] is None or x[0] <= now_dt) and (x[1] is None or now_dt <= x[1])]
            if open_rounds:
                pick = min(open_rounds, key=lambda x: x[1] or far)
                start_dt, end_dt, round_name = pick
            else:
                future = [x for x in rounds if x[0] and x[0] > now_dt]
                if future:
                    pick = min(future, key=lambda x: x[0])
                    start_dt, end_dt, round_name = pick
                elif rounds:
                    pick = max(rounds, key=lambda x: x[1] or datetime.min.replace(tzinfo=timezone.utc))
                    start_dt, end_dt, round_name = pick
        start = jst_date(start_dt)
        end = jst_date(end_dt)
        if r.get("_accepting"):
            status = "受付中"
        elif start and start > today:
            status = "募集開始前"
        elif end and end < today:
            status = "受付終了"
        elif start and end and start <= today <= end:
            status = "受付中"
        else:
            status = "不明"
        days_left = (end - today).days if (status == "受付中" and end) else ""
        rows.append({
            "id": r.get("id", ""),
            "title": r.get("title", ""),
            "institution_name": r.get("institution_name", "") or d.get("institution_name", ""),
            "status": status,
            "current_round": round_name,
            "acceptance_start_date": start.isoformat() if start else "",
            "acceptance_end_date": end.isoformat() if end else "",
            "days_left": days_left,
            "target_area_search": r.get("target_area_search", "") or d.get("target_area_search", ""),
            "target_number_of_employees": r.get("target_number_of_employees", "") or d.get("target_number_of_employees", ""),
            "subsidy_max_limit": r.get("subsidy_max_limit") if r.get("subsidy_max_limit") is not None else (d.get("subsidy_max_limit") or ""),
            "subsidy_rate": d.get("subsidy_rate", ""),
            "industry": d.get("industry", ""),
            "use_purpose": d.get("use_purpose", ""),
            "detail_page_url": d.get("front_subsidy_detail_page_url", ""),
            "_end": end, "_start": start,
        })

    def sort_key(row):
        group = {"受付中": 0, "募集開始前": 1, "不明": 2, "受付終了": 3}[row["status"]]
        if row["status"] == "受付中":
            dl = row["days_left"] if row["days_left"] != "" else 10 ** 9
            return (group, dl, row["title"])
        if row["status"] == "募集開始前":
            return (group, row["_start"].toordinal() if row["_start"] else 10 ** 9, row["title"])
        if row["status"] == "受付終了":
            return (group, -(row["_end"].toordinal() if row["_end"] else 0), row["title"])
        return (group, 0, row["title"])

    rows.sort(key=sort_key)
    cols = ["id", "title", "institution_name", "status", "current_round", "acceptance_start_date",
            "acceptance_end_date", "days_left", "target_area_search",
            "target_number_of_employees", "subsidy_max_limit", "subsidy_rate",
            "industry", "use_purpose", "detail_page_url"]
    with open(dst, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for row in rows:
            w.writerow({c: row[c] for c in cols})
    counts = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    print(f"source: {os.path.basename(list_path)}, records: {len(rows)}, "
          f"details joined: {len(details)}, status: {counts} -> {dst}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
