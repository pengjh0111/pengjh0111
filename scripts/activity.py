"""Refresh the profile from aggregate public activity. Requires only Python 3.10+."""

import json
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

USER = "pengjh0111"
TZ = timezone(timedelta(hours=8))
WEEKS = 12
OUT = Path(__file__).resolve().parents[1] / "assets"


def get(endpoint, params):
    url = "https://api.github.com/search/" + endpoint + "?" + urlencode(params)
    headers = {"User-Agent": "github-profile-activity", "Accept": "application/vnd.github+json"}
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers=headers), timeout=30) as response:
                data = json.load(response)
            if data.get("incomplete_results") is False:
                return data
        except HTTPError as err:
            if err.code not in (403, 429, 500, 502, 503, 504) or attempt == 2:
                raise
            time.sleep(min(65, int(err.headers.get("Retry-After", "60"))))
            continue
        time.sleep(3)
    raise RuntimeError("Incomplete search. Keeping the previous charts.")


def stamp(day):
    return datetime(day.year, day.month, day.day, tzinfo=TZ).astimezone(timezone.utc)


def fetch(kind, start, stop):
    """Split large searches by date. Return only IDs and local dates in memory."""
    is_commit = kind == "commits"
    endpoint = "commits" if is_commit else "issues"
    qualifier = "author-date" if is_commit else "is:pr created"
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    since = stamp(start).strftime(fmt)
    until = (stamp(stop) - timedelta(seconds=1)).strftime(fmt)
    query = f"author:{USER} is:public {qualifier}:{since}..{until}"
    params = dict(q=query, sort="author-date" if is_commit else "created",
                  order="asc", per_page=100, page=1)
    page = get(endpoint, params)
    total = page["total_count"]
    if total > 1000:
        mid = start + (stop - start) // 2
        if mid == start:
            raise RuntimeError("Daily search exceeds the API limit.")
        return fetch(kind, start, mid) | fetch(kind, mid, stop)
    dates = {}
    received = set()
    for n in range(1, (total + 99) // 100 + 1):
        if n > 1:
            params["page"] = n
            page = get(endpoint, params)
        if page["total_count"] != total:
            raise RuntimeError("Search changed during pagination.")
        for item in page["items"]:
            received.add(item["url"])
            if is_commit:
                if item["repository"]["private"]:
                    raise RuntimeError("Unexpected non-public search result.")
                key, raw = item["sha"], item["commit"]["author"]["date"]
            else:
                key, raw = item["id"], item["created_at"]
            day = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(TZ).date()
            if not start <= day < stop:
                raise RuntimeError("Date outside the requested range.")
            dates[key] = day
    if len(received) != total:
        raise RuntimeError("Incomplete pagination. Keeping the previous charts.")
    return dates


def aggregate(stop):
    start = stop - timedelta(weeks=WEEKS)
    commits = Counter(fetch("commits", start, stop).values())
    pulls = Counter(fetch("pulls", start, stop).values())
    days = [start + timedelta(days=i) for i in range(7 * WEEKS)]
    series = []
    for n in range(WEEKS):
        week = days[n * 7:(n + 1) * 7]
        series.append((sum(commits[d] for d in week), sum(pulls[d] for d in week),
                       sum(bool(commits[d] or pulls[d]) for d in week)))
    weekdays = [sum(commits[d] for d in days if d.weekday() == i) for i in range(7)]
    return series, weekdays


def chart(stop, series, weekdays, compact):
    width, height = (480, 404) if compact else (960, 408)
    first = stop - timedelta(weeks=WEEKS)
    last = stop - timedelta(days=1)
    span = f"{first:%b %d} – {last:%b %d, %Y}"
    if first.year != last.year:
        span = f"{first:%b %d, %Y} – {last:%b %d, %Y}"
    totals = list(map(sum, zip(*series)))
    assert totals[0] == sum(weekdays)
    a = [f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="title desc">
  <title id="title">Public activity · {span}</title>
  <desc id="desc">{totals[0]} commits, {totals[1]} pull requests opened, {totals[2]} active days. Weekly counts run from oldest to newest. Commits by weekday from Monday through Sunday: {", ".join(map(str, weekdays))}.</desc>
  <style>
    text {{font-family:Arial,Helvetica,sans-serif;fill:#152d45}}
    .bg {{fill:#f7f9fc;stroke:#d6e0eb}}
    .rule {{stroke:#d5dfeb}}
    .muted {{fill:#4e647b}}
    .track {{fill:#dbe4ef}}
    .c0 {{fill:#00877c}}
    .c1 {{fill:#2979d6}}
    .c2 {{fill:#8953cf}}
    @media (prefers-color-scheme: dark) {{
      text {{fill:#edf5ff}}
      .bg {{fill:#101e30;stroke:#2c4057}}
      .rule {{stroke:#2e4056}}
      .muted {{fill:#b1c3d8}}
      .track {{fill:#283c53}}
      .c0 {{fill:#53dabb}}
      .c1 {{fill:#7cbaff}}
      .c2 {{fill:#c3a0ff}}
    }}
  </style>
  <rect class="bg" x=".5" y=".5" width="{width-1}" height="{height-1}" rx="16"/>''']

    def label(x, y, s, size, weight=400, css="", anchor="start"):
        a.append(f'  <text x="{x}" y="{y}" class="{css}" text-anchor="{anchor}" font-size="{size}" font-weight="{weight}">{s}</text>')

    def rule(x1, y1, x2, y2):
        a.append(f'  <path class="rule" d="M{x1} {y1}L{x2} {y2}"/>')

    margin = 19 if compact else 32
    label(margin, 33, f"Last {WEEKS} weeks", 18, 700)
    label(width - margin, 33, span, 16 if compact else 17, 400, "muted", "end")
    rule(margin, 51, width - margin, 51)
    box = width // 3
    for i, name in enumerate(["Commits", "PRs opened", "Active days"]):
        x = i * box + margin
        if i:
            rule(i * box, 70, i * box, 178)
        label(x, 86, name, 17 if compact else 18, 600, "muted")
        label(x - 1, 132, f"{totals[i]:,}", 39 if compact else 43, 700, f"c{i}")
        weekly = [week[i] for week in series]
        high = max(max(weekly), 1)
        step = (box - margin * 2) / WEEKS
        for n, value in enumerate(weekly):
            h = max(2, round(value * 33 / high)) if value else 2
            css = f"c{i}" if value else "track"
            a.append(f'  <rect x="{x+n*step:.1f}" y="{180-h}" width="{step*.72:.1f}" height="{h}" rx="1.5" class="{css}"/>')

    rule(margin, 204, width - margin, 204)
    label(margin, 239, "Commits by weekday", 18, 700)
    step = (width - 2 * margin) / 7
    for i, (name, value) in enumerate(zip(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"), weekdays)):
        x = round(margin + step * (i + .5))
        h = max(4, round(value * 78 / max(max(weekdays), 1))) if value else 0
        size = int(step * .58)
        a.append(f'  <rect x="{x-size/2}" y="{359-max(3,h)}" width="{size}" height="{max(3,h)}" rx="{min(5,max(3,h)/2)}" class="{"c0" if value else "track"}"/>')
        label(x, 347 - h, value, 17, 600, "", "middle")
        label(x, 383, name, 16, 400, "muted", "middle")
    a.append("</svg>")
    return "\n".join(a) + "\n"


def main():
    # Exclude the current local day so all twelve bins span seven full days.
    stop = datetime.now(TZ).date()
    series, weekdays = aggregate(stop)
    charts = {name: chart(stop, series, weekdays, small)
              for small, name in [(False, "activity.svg"), (True, "activity-compact.svg")]}
    for name, svg in charts.items():
        (OUT / name).write_text(svg, encoding="utf-8")


if __name__ == "__main__":
    main()
