"""Refresh the profile from aggregate public activity. Requires only Python 3.10+."""

import json
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from itertools import groupby
from pathlib import Path
from typing import NamedTuple
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

USER = "pengjh0111"
TZ = timezone(timedelta(hours=8))
WEEKS = 12
OUT = Path(__file__).resolve().parents[1] / "assets"


class Activity(NamedTuple):
    weeks: list[tuple[int, int, int]]
    weekdays: list[int]
    active_repos: int
    merged_prs: int
    longest_streak: int


class IncompleteSearch(RuntimeError):
    """The date range needs to be subdivided before it can be counted."""


def get(endpoint, params):
    url = "https://api.github.com/search/" + endpoint + "?" + urlencode(params)
    headers = {"User-Agent": "github-profile-activity", "Accept": "application/vnd.github+json"}
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers=headers), timeout=30) as response:
                data = json.load(response)
            if data.get("incomplete_results") is not False:
                raise IncompleteSearch("GitHub returned a partial result.")
            return data
        except HTTPError as err:
            if err.code not in (403, 429, 500, 502, 503, 504) or attempt == 2:
                raise
            time.sleep(min(65, int(err.headers.get("Retry-After", "60"))))
            continue


def stamp(day):
    return datetime(day.year, day.month, day.day, tzinfo=TZ).astimezone(timezone.utc)


def query(qualifier, start, stop):
    """Convert [start, stop) in China Standard Time to inclusive UTC bounds."""
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    since = stamp(start).strftime(fmt)
    until = (stamp(stop) - timedelta(seconds=1)).strftime(fmt)
    return f"author:{USER} is:public {qualifier}:{since}..{until}"


def fetch(kind, start, stop):
    """Discard partial pages and retry with non-overlapping local date ranges."""
    if start >= stop:
        raise ValueError("Expected at least one complete day.")
    try:
        return fetch_window(kind, start, stop)
    except IncompleteSearch:
        mid = start + (stop - start) // 2
        if mid == start:
            raise
    earlier, repos_a = fetch(kind, start, mid)
    later, repos_b = fetch(kind, mid, stop)
    return earlier | later, repos_a | repos_b


def fetch_window(kind, start, stop):
    is_commit = kind == "commits"
    endpoint = "commits" if is_commit else "issues"
    qualifier = {"commits": "author-date", "pulls": "is:pr created",
                 "merged": "is:pr is:merged merged"}[kind]
    params = dict(q=query(qualifier, start, stop), sort="author-date" if is_commit else "created",
                  order="asc", per_page=100, page=1)
    page = get(endpoint, params)
    total = page["total_count"]
    if total > 1000:
        raise IncompleteSearch("Search exceeds the API limit.")
    dates = {}
    repos = set()
    received = set()
    for n in range(1, (total + 99) // 100 + 1):
        if n > 1:
            params["page"] = n
            page = get(endpoint, params)
        if page["total_count"] != total:
            raise IncompleteSearch("Search changed during pagination.")
        for item in page["items"]:
            received.add(item["url"])
            if is_commit:
                if item["repository"]["private"]:
                    raise RuntimeError("Unexpected non-public search result.")
                repos.add(item["repository"]["url"].casefold())
                key, raw = item["sha"], item["commit"]["author"]["date"]
            else:
                repos.add(item["repository_url"].casefold())
                key = item["id"]
                raw = (item["pull_request"]["merged_at"] if kind == "merged"
                       else item["created_at"])
            day = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(TZ).date()
            if not start <= day < stop:
                raise RuntimeError("Date outside the requested range.")
            dates[key] = day
    if len(received) != total:
        raise IncompleteSearch("Incomplete pagination.")
    return dates, repos


def aggregate(stop):
    start = stop - timedelta(weeks=WEEKS)
    commit_dates, commit_repos = fetch("commits", start, stop)
    pull_dates, pull_repos = fetch("pulls", start, stop)
    commits = Counter(commit_dates.values())
    pulls = Counter(pull_dates.values())
    # PRs can be merged in this interval even if opened before it.
    merged, _ = fetch("merged", start, stop)
    days = [start + timedelta(days=i) for i in range(7 * WEEKS)]
    active = [bool(commits[d] or pulls[d]) for d in days]
    streak = max((sum(run) for present, run in groupby(active) if present), default=0)
    series = []
    for n in range(WEEKS):
        week = days[n * 7:(n + 1) * 7]
        series.append((sum(commits[d] for d in week), sum(pulls[d] for d in week),
                       sum(active[n * 7:(n + 1) * 7])))
    weekdays = [sum(commits[d] for d in days if d.weekday() == i) for i in range(7)]
    return Activity(series, weekdays, len(commit_repos | pull_repos), len(merged), streak)


def chart(stop, activity, compact):
    series, weekdays, repos, merged, streak = activity
    width, height = (480, 456) if compact else (960, 413)
    first = stop - timedelta(weeks=WEEKS)
    last = stop - timedelta(days=1)
    span = f"{first:%b %d} – {last:%b %d, %Y}"
    if first.year != last.year:
        span = f"{first:%b %d, %Y} – {last:%b %d, %Y}"
    totals = list(map(sum, zip(*series)))
    assert totals[0] == sum(weekdays)
    a = [f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="title desc">
  <title id="title">Public activity · {span}</title>
  <desc id="desc">{totals[0]} commits, {totals[1]} pull requests opened, {totals[2]} active days. {repos} active repositories, {merged} pull requests merged, longest streak of {streak} days. Weekly counts run from oldest to newest. Commits by weekday from Monday through Sunday: {", ".join(map(str, weekdays))}.</desc>
  <style>
    svg {{ --ink:#183945; --soft:#526a76; --rule:#d2dfe1; --jade:#087d72; --blue:#3d659e; --red:#b34e35; --surface:#f8fbfb }}
    @media (prefers-color-scheme:dark) {{
      svg {{ --ink:#eef4f5; --soft:#a6bbc5; --rule:#304752; --jade:#67d8be; --blue:#96bdf9; --red:#ff9d7e; --surface:#101d25 }}
    }}
    text {{font-family:Arial,Helvetica,sans-serif;fill:var(--ink);font-variant-numeric:tabular-nums}}
    .muted {{fill:var(--soft)}} .accent {{fill:currentColor}}
    .jade {{color:var(--jade)}} .blue {{color:var(--blue)}} .red {{color:var(--red)}}
    .hair {{stroke:var(--rule);stroke-width:1}}
    .value {{font-family:Georgia,"Times New Roman",serif;font-weight:bold;letter-spacing:-1px}}
  </style>
  <defs>
    <pattern id="hatch" width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(36)">
      <path d="M0 0V7" stroke="#fff" stroke-width="2" opacity=".24"/>
    </pattern>''']
    for color in ("jade", "blue", "red"):
        for effect, op1, op2 in (("wash", .28, 0), ("bar", .96, .48)):
            a.append(f'''    <linearGradient id="{color}-{effect}" x2="0" y2="1" class="{color}">
      <stop stop-color="currentColor" stop-opacity="{op1}"/>
      <stop offset="1" stop-color="currentColor" stop-opacity="{op2}"/>
    </linearGradient>''')
    a.append("  </defs>")

    def label(x, y, s, size, weight=400, css="", anchor="start"):
        a.append(f'  <text x="{x}" y="{y}" class="{css}" text-anchor="{anchor}" font-size="{size}" font-weight="{weight}">{s}</text>')

    def rule(x1, y1, x2, y2, dash="none"):
        a.append(f'  <path class="hair" stroke-dasharray="{dash}" d="M{x1} {y1}L{x2} {y2}"/>')

    pad = 16 if compact else 24
    a.append(f'  <rect x=".5" y=".5" width="{width-1}" height="{height-1}" rx="14" fill="var(--surface)" class="hair"/>')
    a.append(f'  <g transform="translate({pad} 15)" fill="none" stroke="var(--soft)" stroke-width="1.65" stroke-linecap="round"><rect y="2" width="17" height="15" rx="3"/><path d="M4 0v4M13 0v4M0 7h17M5 11h2"/></g>')
    label(pad+27, 30, f"Last {WEEKS} weeks", 17, 600)
    label(width-pad, 30, span, 16 if compact else 17, 400, "muted", "end")
    rule(pad, 46, width-pad, 46)

    # Three separate local scales. Limit each path segment to the range of its two samples.
    icons = (
        '<circle cx="10" cy="10" r="5"/><path d="M0 10h5m10 0h5"/>',
        '<circle cx="4" cy="4" r="2.4"/><circle cx="4" cy="16" r="2.4"/><circle cx="16" cy="16" r="2.4"/><path d="M4 6.4v7.2M16 13.6V8q0-4-4-4h-2m2.8-2.8L10 4l2.8 2.8"/>',
        '<path d="M0 11h4l3-8 5 14 3-9 2 3h3"/>',
    )
    box = width // 3
    secondary = (("Active repos", f"{repos:,}"), ("PRs merged", f"{merged:,}"),
                 ("Longest streak", f"{streak}d"))
    for i, (name, color) in enumerate(zip(("Commits", "PRs opened", "Active days"), ("jade", "blue", "red"))):
        x = i * box + pad
        if i:
            rule(i*box, 64, i*box, 234 if compact else 196)
        a.append(f'  <g class="{color}">')
        a.append(f'    <g transform="translate({x} 65)" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" fill="none">{icons[i]}</g>')
        label(x+26, 81, name, 16 if compact else 18, 600)
        label(x-1, 125 if compact else 143, f"{totals[i]:,}", 41 if compact else 49, 700, "value")
        vals = [week[i] for week in series]
        peak = max(1, max(vals))
        start = x+3 if compact else x+max(89, 29*len(f"{totals[i]:,}")+16)
        end = x+box-2*pad-4
        step = (end-start)/(len(vals)-1)
        floor = 170 if compact else 143
        points = [(start+j*step, floor-v*(30 if compact else 51)/peak) for j, v in enumerate(vals)]
        d = f"M{start} {points[0][1]:.2f}"
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            mid = (x0+x1)/2
            d += f"C{mid:.1f} {y0:.2f} {mid:.1f} {y1:.2f} {x1:.1f} {y1:.2f}"
        a.append(f'    <path d="{d}V{floor+6}H{start}Z" fill="url(#{color}-wash)"/>')
        a.append(f'    <path d="{d}" fill="none" stroke="currentColor" stroke-width="2.15" stroke-linecap="round"/>')
        for px, py in points[:-1]:
            a.append(f'    <circle cx="{px:.1f}" cy="{py:.2f}" r="1.6" fill="currentColor"/>')
        for radius, opacity in ((6, .17), (3.2, 1)):
            a.append(f'    <circle cx="{end}" cy="{points[-1][1]:.2f}" r="{radius}" fill="currentColor" opacity="{opacity}"/>')
        title, count = secondary[i]
        divider = 186 if compact else 161
        rule(x, divider, end+4, divider)
        if compact:
            label(x, divider+20, title, 15, 400, "muted")
            label(x, divider+47, count, 24, 600, "accent")
        else:
            label(x, divider+28, title, 17, 400, "muted")
            label(end+4, divider+28, count, 22, 600, "accent", "end")
        a.append("  </g>")

    top = 256 if compact else 214
    rule(pad, top, width-pad, top)
    label(pad, top+33, "Commits by weekday", 18, 600)
    floor = height-40
    peak = max(1, max(weekdays))
    span_h = floor-top-69
    step = (width-2*pad)/7
    for n in (1, 2, 3):
        y = round(floor-n*span_h/3, 1)
        rule(pad, y, width-pad, y, "3 5")
    for i, (name, value) in enumerate(zip(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"), weekdays)):
        x = round(pad + step*(i+.5))
        h = round(value*span_h/peak, 2)
        size = round(step*(.54 if compact else .46))
        y = floor-h
        if value:
            r = min(6, h/2)
            d = f"M{x-size/2} {floor}V{y+r}q0 {-r} {r} {-r}h{size-2*r}q{r} 0 {r} {r}V{floor}Z"
            color = "jade" if i < 5 else "blue"
            a.append(f'  <path d="{d}" fill="url(#{color}-bar)"/>')
            a.append(f'  <path d="{d}" fill="url(#hatch)"/>')
        label(x, y-9, value, 16 if compact else 17, 600, "", "middle")
        label(x, floor+25, name, 16, 400, "muted", "middle")
    rule(pad, floor, width-pad, floor)
    a.append("</svg>")
    return "\n".join(a) + "\n"


def main():
    # Exclude the current local day so all twelve bins span seven full days.
    stop = datetime.now(TZ).date()
    activity = aggregate(stop)
    charts = {name: chart(stop, activity, small)
              for small, name in [(False, "activity.svg"), (True, "activity-compact.svg")]}
    for name, svg in charts.items():
        (OUT / name).write_text(svg, encoding="utf-8")


if __name__ == "__main__":
    main()
