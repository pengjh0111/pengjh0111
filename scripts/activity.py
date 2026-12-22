"""Refresh the profile from aggregate public activity. Requires only Python 3.10+."""

import json
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from typing import NamedTuple
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

USER = "pengjh0111"
TZ = timezone(timedelta(hours=8))
WEEKS = 12
OUT = Path(__file__).resolve().parents[1] / "assets"


class Metrics(NamedTuple):
    commits: int
    opened_prs: int
    active_days: int
    active_repos: int
    merged_prs: int
    longest_streak: int


class Activity(NamedTuple):
    totals: Metrics
    weeks: list[Metrics]
    weekdays: list[int]
    daily: list[int]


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
                repo = item["repository"]["url"]
                key, raw = item["sha"], item["commit"]["author"]["date"]
            else:
                repo = item["repository_url"]
                key = item["id"]
                raw = (item["pull_request"]["merged_at"] if kind == "merged"
                       else item["created_at"])
            day = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(TZ).date()
            if not start <= day < stop:
                raise RuntimeError("Date outside the requested range.")
            dates[key] = day
            repos.add((repo.casefold(), day))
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
    daily = [commits[d] + pulls[d] for d in days]
    merges = Counter(merged.values())
    repos = {d: set() for d in days}
    for name, day in commit_repos | pull_repos:
        repos[day].add(name)
    # A streak may have started before this weekly bin, but never before the window.
    streaks = {}
    run = 0
    for d, count in zip(days, daily):
        run = run + 1 if count else 0
        streaks[d] = run

    def metrics(period):
        return Metrics(sum(commits[d] for d in period), sum(pulls[d] for d in period),
                       sum(streaks[d] > 0 for d in period),
                       len(set().union(*(repos[d] for d in period))),
                       sum(merges[d] for d in period), max(streaks[d] for d in period))

    series = [metrics(days[i:i+7]) for i in range(0, len(days), 7)]
    weekdays = [sum(commits[d] for d in days if d.weekday() == i) for i in range(7)]
    return Activity(metrics(days), series, weekdays, daily)


def chart(stop, activity, compact):
    totals, series, weekdays, daily = activity
    repos, merged, streak = totals[3:]
    width, height = (480, 851) if compact else (960, 476)
    first = stop - timedelta(weeks=WEEKS)
    last = stop - timedelta(days=1)
    span = f"{first:%b %d} – {last:%b %d, %Y}"
    if first.year != last.year:
        span = f"{first:%b %d, %Y} – {last:%b %d, %Y}"
    assert totals.commits == sum(weekdays)
    assert totals.commits + totals.opened_prs == sum(daily)
    assert totals.active_days == sum(v > 0 for v in daily)
    a = [f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="title desc">
  <title id="title">Public activity · {span}</title>
  <desc id="desc">{totals[0]} commits, {totals[1]} pull requests opened, {totals[2]} active days. {repos} active repositories, {merged} pull requests merged, longest streak of {streak} days. Weekly trends run from oldest to newest. The calendar counts commits and PRs opened per day. Commits by weekday from Monday through Sunday: {", ".join(map(str, weekdays))}.</desc>
  <style>
    svg {{ --ink:#183945; --soft:#526a76; --rule:#d2dfe1; --jade:#087d72; --blue:#3d659e; --red:#b34e35; --surface:#f8fbfb }}
    @media (prefers-color-scheme:dark) {{
      svg {{ --ink:#eef4f5; --soft:#a6bbc5; --rule:#304752; --jade:#67d8be; --blue:#96bdf9; --red:#ff9d7e; --surface:#101d25 }}
    }}
    text {{font-family:Arial,Helvetica,sans-serif;fill:var(--ink);font-variant-numeric:tabular-nums}}
    .muted {{fill:var(--soft)}}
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

    # Pair related metrics on wide screens. On phones each pair shares a column.
    labels = ("Commits", "PRs opened", "Active days", "Active repos", "PRs merged", "Longest streak")
    icons = (
        '<circle cx="10" cy="10" r="5"/><path d="M0 10h5m10 0h5"/>',
        '<circle cx="4" cy="4" r="2.4"/><circle cx="4" cy="16" r="2.4"/><circle cx="16" cy="16" r="2.4"/><path d="M4 6.4v7.2M16 13.6V8q0-4-4-4h-2m2.8-2.8L10 4l2.8 2.8"/>',
        '<path d="M0 11h4l3-8 5 14 3-9 2 3h3"/>',
        '<path d="M3 16V4a2 2 0 0 1 2-2h12v16H5a2 2 0 0 1 0-4h12M7 6v4"/>',
        '<circle cx="4" cy="3.5" r="2.5"/><circle cx="4" cy="16.5" r="2.5"/><circle cx="16" cy="11" r="2.5"/><path d="M4 6v8M4 6q2 5 9 5"/>',
        '<path d="M10 19C3 19 1 12 5 6c0 3 2 4 2 4C7 6 11 5 10 1c4 2 8 7 7 12a7 7 0 0 1-7 6Z"/><path d="M10 19q-5-2 0-8 5 6 0 8Z"/>',
    )
    for i in range(6):
        column = i % 3 if compact else 2*(i % 3) + i//3
        mid = 80 + 160*column
        top = 67 + (154 if compact and i >= 3 else 0)
        color = ("jade", "blue", "red")[i % 3]
        if column and (compact or column % 2 == 0):
            rule(mid-80, top, mid-80, top+125)
        a.append(f'  <g class="{color}">')
        offset = (47, 60, 60, 62, 60, 69)[i]
        a.append(f'    <g transform="translate({mid-offset} {top})" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" fill="none">{icons[i]}</g>')
        label(mid-offset+26, top+16, labels[i], 16, 600)
        count = f"{totals[i]:,}" + ("d" if i == 5 else "")
        label(mid, top+70, count, min(48, 218//len(count)), 700, "value", "middle")
        vals = [week[i] for week in series]
        peak = max(1, max(vals))
        floor = top+124
        start, end = mid-60, mid+60
        if i >= 3:
            for j, v in enumerate(vals):
                h = round(37*v/peak, 1) if v else 3
                a.append(f'    <rect x="{start+10*j+1}" y="{floor-h}" width="8" height="{h}" rx="1.5" fill="currentColor" opacity="{.85 if v else .22}"/>')
        else:
            # The control points stay between adjacent samples, even at isolated peaks.
            step = (end-start)/(len(vals)-1)
            points = [(start+j*step, floor-v*37/peak) for j, v in enumerate(vals)]
            d = f"M{start} {points[0][1]:.2f}"
            for (x0, y0), (x1, y1) in zip(points, points[1:]):
                x = (x0+x1)/2
                d += f"C{x:.1f} {y0:.2f} {x:.1f} {y1:.2f} {x1:.1f} {y1:.2f}"
            a.append(f'    <path d="{d}V{floor+6}H{start}Z" fill="url(#{color}-wash)"/>')
            a.append(f'    <path d="{d}" fill="none" stroke="currentColor" stroke-width="2.15" stroke-linecap="round"/>')
            for px, py in points[:-1]:
                a.append(f'    <circle cx="{px:.1f}" cy="{py:.2f}" r="1.6" fill="currentColor"/>')
            for radius, opacity in ((6, .17), (3.2, 1)):
                a.append(f'    <circle cx="{end}" cy="{points[-1][1]:.2f}" r="{radius}" fill="currentColor" opacity="{opacity}"/>')
        a.append("  </g>")

    # Keep calendar weeks aligned to Mondays. The two partial weeks get blank margins.
    top = 366 if compact else 212
    rule(pad, top, width-pad, top)
    right = 480-pad
    label(pad, top+35, "Daily activity", 20, 600)
    label(right-140, top+34, "Less", 15, 400, "muted", "end")
    label(right, top+34, "More", 15, 400, "muted", "end")

    def cell(x, y, level, w, h):
        opacity = (.58, .34, .55, .76, 1)[level]
        fill = "var(--jade)" if level else "var(--rule)"
        a.append(f'  <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="4" fill="{fill}" opacity="{opacity}"/>')

    for level in range(5):
        cell(right-132+18*level, top+22, level, 14, 14)
    days = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    origin = pad+46
    columns = (first.weekday()+len(daily)+6)//7
    pitch = (right-origin+5)/columns
    for row in range(0, 7, 2):
        label(pad, top+92+24*row, days[row], 15, 400, "muted")
    # Center labels over the visible days, including months sharing a boundary week.
    months = {}
    for n, value in enumerate(daily):
        col, row = divmod(n+first.weekday(), 7)
        x = round(origin+col*pitch)
        day = first+timedelta(days=n)
        months.setdefault(day.strftime("%b"), []).append(x)
        level = sum(value >= limit for limit in (1, 3, 10, 30))
        cell(x, top+77+24*row, level, round(pitch)-5, 19)
    for name, xs in months.items():
        center = round((xs[0]+xs[-1]+pitch-5)/2)
        label(center, top+65, name, 15, 400, "muted", "middle")

    if compact:
        top += 262
        rule(pad, top, width-pad, top)
    else:
        rule(480, top+22, 480, height-20)
    left = pad if compact else 480+pad
    label(left, top+35, "Commits by weekday", 20, 600)
    floor = height-41
    peak = max(1, max(weekdays))
    span_h = floor-top-80
    step = (width-pad-left)/7
    for n in (1, 2, 3):
        y = round(floor-n*span_h/3, 1)
        rule(left, y, width-pad, y, "3 5")
    for i, (name, value) in enumerate(zip(days, weekdays)):
        x = round(left + step*(i+.5))
        h = round(value*span_h/peak, 2)
        size = round(step*.54)
        y = floor-h
        if value:
            r = min(6, h/2)
            d = f"M{x-size/2} {floor}V{y+r}q0 {-r} {r} {-r}h{size-2*r}q{r} 0 {r} {r}V{floor}Z"
            color = "jade" if i < 5 else "blue"
            a.append(f'  <path d="{d}" fill="url(#{color}-bar)"/>')
            a.append(f'  <path d="{d}" fill="url(#hatch)"/>')
        label(x, y-9, value, 16, 600, "", "middle")
        label(x, floor+25, name, 16, 400, "muted", "middle")
    rule(left, floor, width-pad, floor)
    a.append("</svg>")
    return "\n".join(a) + "\n"


def publish(stop, activity):
    # Relative GitHub raw URLs can lose their query string on redirect.
    # Change both filenames together so a cached chart can't mask new data.
    readme = OUT.parent / "README.md"
    original = readme.read_text(encoding="utf-8")
    charts = {suffix: chart(stop, activity, bool(suffix)) for suffix in ("", "-compact")}
    version = sha256("".join(charts.values()).encode()).hexdigest()[:12]
    updated = original
    old_files = []
    new_files = {}
    for suffix, svg in charts.items():
        stem = f"activity{suffix}"
        refs = re.findall(rf'(?<=\./assets/){stem}(?:-[0-9a-f]{{12}})?\.svg(?=")', original)
        if len(refs) != 1:
            raise ValueError(f"Expected one {stem} image reference in README.md.")
        name = f"{stem}-{version}.svg"
        updated = updated.replace(f'./assets/{refs[0]}"', f'./assets/{name}"')
        new_files[OUT / name] = svg
        old_files.append(OUT / refs[0])

    for path, svg in new_files.items():
        path.write_text(svg, encoding="utf-8")
    if updated != original:
        readme.write_text(updated, encoding="utf-8")
    for path in old_files:
        if path not in new_files:
            path.unlink(missing_ok=True)


def main():
    # Exclude the current local day so all twelve bins span seven full days.
    stop = datetime.now(TZ).date()
    publish(stop, aggregate(stop))


if __name__ == "__main__":
    main()
