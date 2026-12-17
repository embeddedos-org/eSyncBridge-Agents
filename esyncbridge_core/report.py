"""Markdown rendering for inventories and plans (GitHub job summaries, PR comments, files)."""
from __future__ import annotations

from collections import Counter
from typing import Any

TOP = 15


def _cell(text: Any) -> str:
    s = "" if text is None else str(text)
    return s.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").replace("\r", " ")[:120]


def _link(text: Any, url: str | None) -> str:
    label = _cell(text).replace("[", "\\[").replace("]", "\\]")
    return f"[{label}]({url})" if url and url.startswith("https://") else label


def _check(doc: Any, schema: str) -> None:
    if not isinstance(doc, dict) or doc.get("schema") != schema or doc.get("version") != 1:
        raise ValueError(f"not a version 1 {schema} document")


def render_inventory(inv: dict[str, Any]) -> str:
    _check(inv, "esyncbridge-inventory")
    out = ["# eSyncBridge repository report", "",
           (f"Generated {inv.get('generated_at')} by {inv['tool']['name']} {inv['tool']['version']} "
            f"(read-only, {inv.get('api_requests', 0)} API requests to {inv.get('api_host')})."), ""]
    for snap in inv["repositories"]:
        out += _render_repo(snap)
    return "\n".join(out).rstrip() + "\n"


def _render_repo(s: dict[str, Any]) -> list[str]:
    repo, summ = s["repository"], s["summary"]
    out = [f"## {_link(repo['full_name'], repo.get('html_url'))}", ""]
    meta = [repo.get("visibility") or ("private" if repo.get("private") else "public"),
            f"default branch `{_cell(repo.get('default_branch'))}`"]
    if repo.get("archived"):
        meta.append("archived")
    if s.get("incremental_since"):
        meta.append(f"issues updated since {s['incremental_since']}")
    out += [" · ".join(meta), ""]
    sections = set(s.get("sections", []))
    rows = []
    if "issues" in sections:
        rows += [("Open issues", summ["issues_open"]), ("Open bugs", summ["bugs_open"]),
                 ("Closed issues (in window)", summ["issues_closed"])]
    if "pulls" in sections:
        rows += [("Open pull requests", summ["pulls_open"]), ("Draft pull requests", summ["pulls_draft"]),
                 ("Merged pull requests (in window)", summ["pulls_merged"])]
    if "contributors" in sections:
        kinds = ", ".join(f"{k}: {v}" for k, v in sorted(summ["contributors_by_kind"].items())) or "none"
        rows.append(("Contributors", f"{summ['contributors']} ({kinds})"))
    if "workflows" in sections:
        concl = ", ".join(f"{k}: {v}" for k, v in sorted(summ["workflow_conclusions"].items())) or "none"
        rows.append((f"Recent workflow runs ({summ['workflow_runs']})", concl))
    if "releases" in sections:
        rows.append(("Latest release", summ["latest_release"] or "none"))
        rows.append(("Releases / tags", f"{summ['releases']} / {summ['tags']}"))
    if rows:
        out += ["| Metric | Value |", "|---|---|"] + [f"| {a} | {_cell(b)} |" for a, b in rows] + [""]

    bugs = [i for i in s["issues"] if i["state"] == "open" and i["is_bug"]]
    if bugs:
        out += [f"### Open bugs ({len(bugs)})", "", "| # | Title | Labels | Assignees | Updated |", "|---|---|---|---|---|"]
        for i in bugs[:TOP]:
            out.append(f"| {_link(i['number'], i['html_url'])} | {_cell(i['title'])} | {_cell(', '.join(i['labels']))}"
                       f" | {_cell(', '.join(i['assignees']) or '-')} | {_cell((i['updated_at'] or '')[:10])} |")
        if len(bugs) > TOP:
            out.append(f"| | …and {len(bugs) - TOP} more | | | |")
        out.append("")

    open_prs = [p for p in s["pulls"] if p["state"] == "open"]
    if open_prs:
        out += [f"### Open pull requests ({len(open_prs)})", "", "| # | Title | Author | Draft | Reviewers requested |",
                "|---|---|---|---|---|"]
        for p in open_prs[:TOP]:
            out.append(f"| {_link(p['number'], p['html_url'])} | {_cell(p['title'])} | {_cell(p['author'])} | "
                       f"{'yes' if p['draft'] else 'no'} | {_cell(', '.join(p['requested_reviewers']) or '-')} |")
        if len(open_prs) > TOP:
            out.append(f"| | …and {len(open_prs) - TOP} more | | | |")
        out.append("")

    if s["contributors"]:
        out += ["### Top contributors", "", "| Account | Contributions | Kind |", "|---|---|---|"]
        for c in s["contributors"][:TOP]:
            out.append(f"| {_cell(c['login'])} | {c['contributions']} | {c['kind']} |")
        out.append("")

    failed = [r for r in s["workflow_runs"] if r["conclusion"] in ("failure", "timed_out", "startup_failure")]
    if failed:
        by_name = Counter(r["name"] for r in failed)
        out += ["### Failing workflow runs", "", "| Workflow | Failures | Latest |", "|---|---|---|"]
        for name, n in by_name.most_common(TOP):
            latest = next(r for r in failed if r["name"] == name)
            out.append(f"| {_cell(name)} | {n} | {_link(latest['head_branch'] or latest['id'], latest['html_url'])} |")
        out.append("")

    sheet = s.get("timesheet")
    if sheet:
        out += _render_timesheet(sheet)

    if s.get("unavailable"):
        out += ["### Not collected", "", ("Sections that could not be read (missing permission, feature disabled, or "
                                         "rate limit), so their counts above are zero:"), ""]
        out += [f"- **{k}**: {_cell(v)}" for k, v in sorted(s["unavailable"].items())] + [""]
    if s.get("truncated"):
        out += [(f"> Lists cut at max-items: {', '.join(sorted(set(s['truncated'])))}. Counts cover the most recent "
                 "items only; raise `max-items` for a complete count."), ""]
    return out


def _render_timesheet(t: dict[str, Any]) -> list[str]:
    tot = t["totals"]
    out = [f"### Timesheet {t['since']} to {t['until']}", "",
           f"{_hours(tot['minutes'])} h in {tot['entries']} entries, from `/spend` comments.", ""]
    if tot["by_user"]:
        out += ["| Person | Hours |", "|---|---|"]
        out += [f"| {_cell(u)} | {_hours(m)} |" for u, m in sorted(tot["by_user"].items(), key=lambda x: -x[1])[:TOP]]
        out.append("")
    if tot["by_issue"]:
        out += ["| Issue / PR | Hours |", "|---|---|"]
        top = sorted(tot["by_issue"].items(), key=lambda x: -x[1])[:TOP]
        out += [f"| #{_cell(i)} | {_hours(m)} |" for i, m in top]
        out.append("")
    if t["rejected"]:
        out += [f"<details><summary>{len(t['rejected'])} /spend line(s) not counted</summary>", ""]
        for r in t["rejected"][:TOP]:
            out.append(f"- {_link('#' + str(r['issue']), r.get('url'))} by {_cell(r['user'])}: {_cell(r['reason'])}")
        out += ["", "</details>", ""]
    if t["truncated"]:
        out += ["> Comment list cut at the timesheet limit; totals are incomplete. Shorten timesheet-since.", ""]
    return out


def _hours(minutes: int) -> str:
    return f"{minutes / 60:.2f}"


def render_plan(plan: dict[str, Any]) -> str:
    _check(plan, "esyncbridge-plan")
    t, summ = plan["target"], plan["summary"]
    out = [f"# eSyncBridge sync plan (dry run) → {_cell(t['name'])}", "",
           f"Target type `{_cell(t.get('type'))}`. Nothing was written: this release only plans.", "",
           "| Create | Update | Unchanged | Orphaned (not deleted) |", "|---|---|---|---|",
           f"| {summ['create']} | {summ['update']} | {summ['unchanged']} | {summ['orphaned']} |", ""]
    ops = [o for o in plan["operations"] if o["op"] != "orphaned"]
    if ops:
        out += ["| Operation | Source | Fields |", "|---|---|---|"]
        for o in ops[:50]:
            src = o["source"]
            fields = ", ".join(o.get("changed") or sorted(o["fields"]))
            ref = f"{src['repository']}#{src['number']}"
            out.append(f"| {o['op']} | {_link(ref, src['url'])} | {_cell(fields)} |")
        if len(ops) > 50:
            out.append(f"| | …and {len(ops) - 50} more (see the plan JSON) | |")
        out.append("")
    return "\n".join(out).rstrip() + "\n"
