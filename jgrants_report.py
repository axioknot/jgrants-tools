#!/usr/bin/env python3
"""集計CSVから可視化HTMLと通知文を作る。

補助金は募集締切に時間価値があるため、受付中のうち締切が近いもの
（残り30日以内）を前面に出す。HTMLは締切間近の一覧表と、受付中の
残り日数の分布（棒グラフ）で構成する。通知文は、受付中の件数と
締切が近い上位5件に加え、締切まで7日以内の件数と上位の名前、
新規に受付開始したものの件数と上位の名前を示す（集計CSVの
alert_deadline_7d / newly_opened 区分に基づく）。

利用規約（jGrants Web-API 利用規約 第5条）に従い、出典と加工の
明示をHTML末尾と通知文に入れる。国が作成したかのような表現はしない。

使い方: python3 jgrants_report.py 集計.csv 出力.html 通知文.txt
出典：J グランツ
"""
import csv
import html
import json
import os
import sys
import urllib.request
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

SOURCE = "出典：J グランツ"
PROCESSED = ("このコンテンツは、政府公式の補助金申請システム jGrants の Web-API 機能を利用して"
             "取得した情報をもとに Axioknot にて作成されたものです。コンテンツの内容は"
             "日本国政府及び自治体によって保証されたものではありません。")
COLOR = "#3b6ea5"
BUCKETS = ["7日以内", "8〜30日", "31〜90日", "91〜180日", "181日以上", "締切なし・不明"]


def load(path):
    rows = []
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            row["days_left"] = int(row["days_left"]) if row["days_left"] != "" else None
            limit = int(row["subsidy_max_limit"]) if row["subsidy_max_limit"] != "" else None
            row["subsidy_max_limit"] = limit if limit else None  # 0は「上限なし・未定」の表記として扱う
            rows.append(row)
    return rows


def bucket_of(days_left):
    if days_left is None:
        return "締切なし・不明"
    if days_left <= 7:
        return "7日以内"
    if days_left <= 30:
        return "8〜30日"
    if days_left <= 90:
        return "31〜90日"
    if days_left <= 180:
        return "91〜180日"
    return "181日以上"


def man_yen(v):
    if v is None:
        return "—"
    if v >= 10000:
        return "%s万円" % format(round(v / 10000), ",")
    return "%s円" % format(v, ",")


def svg_bars(counts):
    w, h, pad = 960, 300, 44
    top = max(counts.values()) if counts else 1
    bw = (w - pad * 2) / len(BUCKETS)
    parts = ['<svg viewBox="0 0 %d %d" xmlns="http://www.w3.org/2000/svg" role="img">' % (w, h)]
    parts.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#8A877C"/>' % (pad, h - pad, w - pad, h - pad))
    for i, b in enumerate(BUCKETS):
        v = counts.get(b, 0)
        x = pad + i * bw
        bh = (h - pad * 2) * v / top if top else 0
        y = h - pad - bh
        parts.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s"><title>%s: %s件</title></rect>'
                     % (x + 1, y, bw - 2, bh, COLOR, b, format(v, ",")))
        parts.append('<text x="%.1f" y="%.1f" font-size="13" text-anchor="middle" fill="#1C1C1C">%s</text>'
                     % (x + bw / 2, y - 6, format(v, ",")))
        parts.append('<text x="%.1f" y="%d" font-size="12" text-anchor="middle" fill="#55534E">%s</text>'
                     % (x + bw / 2, h - pad + 16, b))
    parts.append("</svg>")
    return "".join(parts)


def render_page(title, kicker, h1, lede, body, foot):
    """共通レポートテンプレート（analysis-hub）でページを組み立てる。

    テンプレートが見つからない環境（パーツ単体での利用）では、
    最小限の埋め込み様式にフォールバックする。
    """
    here = os.path.dirname(os.path.abspath(__file__))
    tpl_path = os.path.join(here, "..", "analysis-hub", "report_template.html")
    try:
        with open(tpl_path, encoding="utf-8") as f:
            tpl = f.read()
    except OSError:
        tpl = None
    if tpl is None:
        return ("<!DOCTYPE html>\n<html lang=\"ja\"><head><meta charset=\"utf-8\">"
                "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
                "<title>%s</title></head><body><h1>%s</h1>%s%s<footer>%s</footer></body></html>"
                % (title, h1, lede, body, foot))
    page = tpl
    for key, val in (("{{TITLE}}", title), ("{{KICKER}}", kicker), ("{{H1}}", h1),
                     ("{{LEDE}}", lede), ("{{BODY}}", body), ("{{FOOT}}", foot)):
        page = page.replace(key, val)
    return page


def section(no, label, title, inner):
    return ('<section class="sec"><div class="sec-head">'
            '<span class="sec-no">%s</span><span class="sec-label">%s</span><h2>%s</h2>'
            '</div>%s</section>' % (no, label, title, inner))


def main(src, html_out, notify_out):
    rows = load(src)
    today = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")
    accepting = [r for r in rows if r["status"] == "受付中"]
    urgent = [r for r in accepting if r["days_left"] is not None and r["days_left"] <= 30]

    if not rows:
        notify_text = "\n".join([
            "【補助金・締切間近まとめ】",
            "集計データがまだありません。収集の実行が前提です。",
            SOURCE,
        ])
        body = '<section class="sec"><p>集計データがまだありません。</p></section>'
        foot = "<p>%s</p><p>%s</p>" % (SOURCE, PROCESSED)
        html_doc = render_page("補助金の締切まとめ", "SUBSIDIES / DEADLINES",
                               "補助金の締切まとめ", "", body, foot)
        with open(html_out, "w", encoding="utf-8") as f:
            f.write(html_doc)
        with open(notify_out, "w", encoding="utf-8") as f:
            f.write(notify_text + "\n")
        print(notify_text)
        return

    lines = ["【補助金・締切間近まとめ】",
             "集計日: %s" % today,
             "受付中: %s件（うち締切まで30日以内: %s件）" % (format(len(accepting), ","), format(len(urgent), ","))]
    within7 = sorted([r for r in accepting if r.get("alert_deadline_7d") == "1"],
                     key=lambda r: (r["days_left"] is None, r["days_left"] or 0, r["title"]))
    lines.append("締切まで7日以内: %s件" % format(len(within7), ","))
    for r in within7[:3]:
        lines.append("・%s（残り%s日）／上限 %s" % (r["title"], r["days_left"], man_yen(r["subsidy_max_limit"])))
    newly = sorted([r for r in accepting if r.get("newly_opened") == "1"],
                   key=lambda r: (r["acceptance_start_date"], r["title"]), reverse=True)
    lines.append("新規受付開始: %s件" % format(len(newly), ","))
    for r in newly[:3]:
        lines.append("・%s（%s開始）／上限 %s" % (r["title"], r["acceptance_start_date"], man_yen(r["subsidy_max_limit"])))
    lines.append("締切が近い順:")
    for r in urgent[:5]:
        lines.append("・%s（残り%s日） %s／上限 %s" % (
            r["acceptance_end_date"], r["days_left"], r["title"], man_yen(r["subsidy_max_limit"])))
    lines.append(SOURCE)
    notify_text = "\n".join(lines)

    counts = OrderedDict((b, 0) for b in BUCKETS)
    for r in accepting:
        counts[bucket_of(r["days_left"])] += 1
    chart = '<div class="chart">%s</div>' % svg_bars(counts)

    trs = []
    for r in urgent[:20]:
        title_cell = html.escape(r["title"])
        if r.get("current_round"):
            title_cell += "（%s）" % html.escape(r["current_round"])
        trs.append("<tr><td>%s</td><td>%s日</td><td class=\"txt\">%s</td><td>%s</td><td class=\"txt\">%s</td></tr>" % (
            html.escape(r["acceptance_end_date"]), r["days_left"],
            title_cell, man_yen(r["subsidy_max_limit"]),
            html.escape(r["target_area_search"])))
    table = ('<div class="table-wrap"><table class="data"><thead><tr>'
             "<th>募集締切</th><th>残り</th><th class=\"txt\">補助金名</th><th>補助上限額</th><th class=\"txt\">対象地域</th>"
             "</tr></thead><tbody>%s</tbody></table></div>" % "".join(trs))
    if not urgent:
        table = "<p>締切まで30日以内の補助金はありません。</p>"

    lede = ('<p class="lede">受付中 %s件のうち、締切まで30日以内は %s件。'
            "締切が近い順に並べています。</p>" % (format(len(accepting), ","), format(len(urgent), ",")))
    body = (section("01", "DEADLINES", "締切間近の補助金（残り30日以内）", table)
            + section("02", "CHART", "受付中の残り日数の分布", chart))
    foot = "<p>%s</p><p>%s</p>" % (SOURCE, PROCESSED)
    html_doc = render_page("補助金の締切まとめ", "SUBSIDIES / DEADLINES",
                           "補助金の締切まとめ", lede, body, foot)
    with open(html_out, "w", encoding="utf-8") as f:
        f.write(html_doc)
    with open(notify_out, "w", encoding="utf-8") as f:
        f.write(notify_text + "\n")
    print(notify_text)

    url = os.environ.get("DISCORD_WEBHOOK_URL")
    if url:
        req = urllib.request.Request(url, data=json.dumps({"content": notify_text}).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": "jgrants-tools/0.1"})
        urllib.request.urlopen(req, timeout=30)
        print("notified: discord webhook")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3])
