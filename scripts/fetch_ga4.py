"""Kéo số liệu Your Snacksona từ GA4 Data API và ghi ra data.json.

Biến môi trường:
  GA4_PROPERTY_ID   ID property GA4 (vd 560121034)
  GOOGLE_APPLICATION_CREDENTIALS  đường dẫn file JSON của service account
  START_DATE        ngày bắt đầu chiến dịch, dạng YYYY-MM-DD (mặc định 2026-11-01)
"""
import datetime as dt
import json
import os
import re

from google.analytics.data_v1beta import BetaAnalyticsDataClient
from google.analytics.data_v1beta.types import (
    DateRange, Dimension, Filter, FilterExpression, Metric, RunReportRequest,
)

PROPERTY = os.environ["GA4_PROPERTY_ID"]
START = os.environ.get("START_DATE") or "2026-11-01"
TZ_OFFSET = dt.timedelta(hours=7)  # giờ Việt Nam

# Các bước — giống trường "Sự kiện" trong Looker
STEPS = [
    ("Truy cập web",    ["page_view", "session_start"]),
    ("Bắt đầu quiz",    ["quiz_start"]),
    ("Hoàn thành quiz", ["quiz_complete"]),
    ("Mở playbook",     ["open_handbook"]),
    ("Tải playbook",    ["download_handbook"]),
    ("Tải ảnh kết quả", ["download_result"]),
    ("Chia sẻ kết quả", ["share_result"]),
]
EVENT_TO_STEP = {e: i for i, (_, evs) in enumerate(STEPS) for e in evs}
ALL_EVENTS = list(EVENT_TO_STEP)

CHANNELS = ["Quảng cáo Facebook", "Seeding", "Mạng xã hội (tự nhiên)", "Trực tiếp / không rõ",
            "Email nội bộ MDLZ", "Zalo", "Tìm kiếm tự nhiên", "Quảng cáo khác", "Giới thiệu khác"]


def channel(sm: str) -> str:
    """Giống trường "Kênh" trong Looker."""
    if sm == "facebook / cpc":
        return "Quảng cáo Facebook"
    if re.search(r"/ (cpc|ppc|paid|ads)$", sm):
        return "Quảng cáo khác"
    if sm == "seeding / direct":
        return "Seeding"
    if sm in ("(direct) / (none)", "(not set)"):
        return "Trực tiếp / không rõ"
    if sm == "mdlz_internal / email":
        return "Email nội bộ MDLZ"
    if "zalo" in sm:
        return "Zalo"
    if re.search(r"/ organic$", sm):
        return "Tìm kiếm tự nhiên"
    if "adsmanager" in sm:
        return "Giới thiệu khác"
    if re.search(r"facebook|tiktok|threads|instagram", sm):
        return "Mạng xã hội (tự nhiên)"
    return "Giới thiệu khác"


client = BetaAnalyticsDataClient()
EVENT_FILTER = FilterExpression(filter=Filter(
    field_name="eventName", in_list_filter=Filter.InListFilter(values=ALL_EVENTS)))


def run(start, end, dims, metrics, event_filter=True):
    rows, offset = [], 0
    while True:
        req = RunReportRequest(
            property=f"properties/{PROPERTY}",
            date_ranges=[DateRange(start_date=start, end_date=end)],
            dimensions=[Dimension(name=d) for d in dims],
            metrics=[Metric(name=m) for m in metrics],
            dimension_filter=EVENT_FILTER if event_filter else None,
            limit=100000, offset=offset,
        )
        res = client.run_report(req)
        for r in res.rows:
            rows.append([v.value for v in r.dimension_values] + [float(v.value) for v in r.metric_values])
        offset += len(res.rows)
        if offset >= res.row_count or not res.rows:
            return rows


def summary(start, end):
    """Số liệu chính xác (người duy nhất) cho một khoảng ngày."""
    site_users = run(start, end, [], ["totalUsers"], event_filter=False)
    out = {"from": start, "to": end,
           "visitors": int(site_users[0][0]) if site_users else 0,
           "steps": [{"users": 0, "events": 0} for _ in STEPS],
           "channels": {c: [0] * len(STEPS) for c in CHANNELS}}
    # Người duy nhất theo bước: hỏi riêng từng bước để không đếm trùng
    # người vừa page_view vừa session_start.
    for i, (_, evs) in enumerate(STEPS):
        f = FilterExpression(filter=Filter(field_name="eventName",
                                           in_list_filter=Filter.InListFilter(values=evs)))
        req = RunReportRequest(property=f"properties/{PROPERTY}",
                               date_ranges=[DateRange(start_date=start, end_date=end)],
                               metrics=[Metric(name="totalUsers"), Metric(name="eventCount")],
                               dimension_filter=f)
        res = client.run_report(req)
        if res.rows:
            out["steps"][i] = {"users": int(float(res.rows[0].metric_values[0].value)),
                               "events": int(float(res.rows[0].metric_values[1].value))}
    for sm, ev, users, _ in run(start, end, ["sessionSourceMedium", "eventName"], ["totalUsers", "eventCount"]):
        out["channels"][channel(sm)][EVENT_TO_STEP[ev]] += int(users)
    return out


def main():
    now = dt.datetime.utcnow() + TZ_OFFSET
    today = now.date()
    iso = lambda d: d.isoformat()

    # 1) Theo ngày × kênh × bước (để chọn khoảng ngày tuỳ ý — ước tính)
    daily = {}
    for d, sm, ev, users, events in run(START, "today", ["date", "sessionSourceMedium", "eventName"],
                                        ["totalUsers", "eventCount"]):
        day = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        key = (day, channel(sm), EVENT_TO_STEP[ev])
        u, e = daily.get(key, (0, 0))
        daily[key] = (u + int(users), e + int(events))
    site_daily = {f"{d[:4]}-{d[4:6]}-{d[6:]}": int(u)
                  for d, u in run(START, "today", ["date"], ["totalUsers"], event_filter=False)}

    # 2) Các khoảng có sẵn — số người duy nhất chính xác
    start_d = dt.date.fromisoformat(START)
    presets = {
        "all": summary(START, iso(today)),
        "7d": summary(iso(max(start_d, today - dt.timedelta(days=6))), iso(today)),
        "30d": summary(iso(max(start_d, today - dt.timedelta(days=29))), iso(today)),
        "yesterday": summary(iso(today - dt.timedelta(days=1)), iso(today - dt.timedelta(days=1))),
        "today": summary(iso(today), iso(today)),
    }

    data = {
        "generated": now.strftime("%Y-%m-%d %H:%M"),
        "start": START,
        "steps": [s for s, _ in STEPS],
        "channels": CHANNELS,
        "presets": presets,
        "siteDaily": site_daily,
        # [ngày, chỉ số kênh, chỉ số bước, số người, số sự kiện]
        "daily": sorted([d, CHANNELS.index(c), s, u, e] for (d, c, s), (u, e) in daily.items()),
    }
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    print("OK", data["generated"], "rows:", len(data["daily"]))


if __name__ == "__main__":
    main()
