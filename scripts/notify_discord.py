#!/usr/bin/env python3
"""Post compact GitHub event, CI, and release cards to Discord using Components V2."""

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

COMPONENTS_V2_FLAG = 32768  # 1 << 15
COLOR_BLURPLE = 0x5865F2
COLOR_GREEN = 0x2EA043
COLOR_RED = 0xDA3633
COLOR_AMBER = 0xD29922


def with_components_url(webhook_url):
    """Ensure ?with_components=true is set on a Discord webhook execution URL."""
    parts = urllib.parse.urlsplit(webhook_url.strip())
    q = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if k != "with_components"]
    q.append(("with_components", "true"))
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(q), parts.fragment))


def build_v2_payload(lines, buttons=(), accent_color=COLOR_BLURPLE):
    """Construct a compact Discord Components V2 container payload (no legacy embeds)."""
    children = [{"type": 10, "content": "\n".join(line for line in lines if line)}]
    if buttons:
        row_items = [
            {"type": 2, "style": 5, "label": label[:80], "url": url}
            for label, url in buttons
            if label and url
        ]
        if row_items:
            children.append({"type": 1, "components": row_items[:5]})
    return {
        "flags": COMPONENTS_V2_FLAG,
        "components": [
            {
                "type": 17,
                "accent_color": int(accent_color),
                "components": children,
            }
        ],
    }


def _short_ref(ref):
    for prefix in ("refs/heads/", "refs/tags/"):
        if ref.startswith(prefix):
            return ref[len(prefix):]
    return ref


def _run_url(env):
    srv = env.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    repo = env.get("GITHUB_REPOSITORY", "")
    run_id = env.get("GITHUB_RUN_ID", "")
    if repo and run_id:
        return f"{srv}/{repo}/actions/runs/{run_id}"
    return f"{srv}/{repo}" if repo else ""


def build_event_payload(event_name, event, env, kind="auto", status="", tag="", version="", zip_name="", release_notes=""):
    repo = env.get("GITHUB_REPOSITORY", "hammer-porter")
    srv = env.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    repo_url = f"{srv}/{repo}"

    if kind == "ci":
        ok = status.lower() == "success"
        ref = _short_ref(env.get("GITHUB_REF", ""))
        sha = (env.get("GITHUB_SHA", "") or "")[:7]
        actor = env.get("GITHUB_ACTOR", "unknown")
        state_lbl = "Passed" if ok else f"Failed ({status or 'unknown'})"
        lines = [
            f"### CI {state_lbl} - {repo}",
            f"Branch: `{ref}` | Commit: `{sha}` | Triggered by `{actor}`",
        ]
        buttons = [("View Run", _run_url(env))]
        return build_v2_payload(lines, buttons=buttons, accent_color=COLOR_GREEN if ok else COLOR_RED)

    if kind == "release":
        rel_tag = tag or _short_ref(env.get("GITHUB_REF", ""))
        is_pre = "-" in rel_tag
        kind_lbl = "Prerelease" if is_pre else "Release"
        notes = (release_notes or "").strip()
        if len(notes) > 700:
            notes = notes[:697] + "..."
        lines = [
            f"### {kind_lbl} Published - {repo} `{rel_tag}`",
            f"Package: `{zip_name}`" if zip_name else "",
            notes,
        ]
        rel_url = f"{repo_url}/releases/tag/{rel_tag}" if rel_tag else f"{repo_url}/releases"
        return build_v2_payload(lines, buttons=[("View Release", rel_url)], accent_color=COLOR_AMBER if is_pre else COLOR_GREEN)

    if event_name == "push":
        ref = _short_ref(event.get("ref") or env.get("GITHUB_REF", ""))
        commits = event.get("commits") or []
        pusher = (event.get("pusher") or {}).get("name") or env.get("GITHUB_ACTOR", "unknown")
        compare = event.get("compare") or repo_url
        if event.get("deleted"):
            return build_v2_payload(
                [f"### Branch Deleted - {repo}", f"`{ref}` deleted by `{pusher}`"],
                buttons=[("Repository", repo_url)],
                accent_color=COLOR_RED,
            )
        commit_lines = []
        for c in commits[:5]:
            cid = (c.get("id") or "")[:7]
            msg = ((c.get("message") or "").splitlines() or [""])[0][:90]
            commit_lines.append(f"- `{cid}` {msg}")
        if len(commits) > 5:
            commit_lines.append(f"- ... and {len(commits) - 5} more")
        lines = [
            f"### Push to `{ref}` - {repo}",
            f"`{len(commits)}` commit(s) by `{pusher}`",
            *commit_lines,
        ]
        return build_v2_payload(lines, buttons=[("View Diff", compare)], accent_color=COLOR_BLURPLE)

    if event_name == "pull_request":
        action = event.get("action", "updated")
        pr = event.get("pull_request") or {}
        merged = bool(pr.get("merged"))
        state_lbl = "merged" if (action == "closed" and merged) else action
        num = pr.get("number") or event.get("number", "?")
        title = (pr.get("title") or "")[:120]
        head = (pr.get("head") or {}).get("ref", "?")
        base = (pr.get("base") or {}).get("ref", "?")
        user = (pr.get("user") or {}).get("login") or env.get("GITHUB_ACTOR", "unknown")
        url = pr.get("html_url") or repo_url
        color = COLOR_GREEN if merged else (COLOR_RED if action == "closed" else COLOR_BLURPLE)
        lines = [
            f"### PR #{num} {state_lbl} - {repo}",
            f"**{title}**",
            f"`{head}` -> `{base}` by `{user}`",
        ]
        return build_v2_payload(lines, buttons=[("Open PR", url)], accent_color=color)

    if event_name in ("issues", "issue_comment"):
        action = event.get("action", "updated")
        issue = event.get("issue") or {}
        num = issue.get("number", "?")
        title = (issue.get("title") or "")[:120]
        if event_name == "issue_comment":
            comment = event.get("comment") or {}
            user = (comment.get("user") or {}).get("login", "unknown")
            body = ((comment.get("body") or "").strip().splitlines() or [""])[0][:160]
            url = comment.get("html_url") or issue.get("html_url") or repo_url
            lines = [
                f"### Comment on #{num} - {repo}",
                f"**{title}** (`{user}`): {body}",
            ]
        else:
            user = (issue.get("user") or {}).get("login", "unknown")
            url = issue.get("html_url") or repo_url
            lines = [
                f"### Issue #{num} {action} - {repo}",
                f"**{title}** by `{user}`",
            ]
        return build_v2_payload(lines, buttons=[("View Issue", url)], accent_color=COLOR_BLURPLE)

    return build_v2_payload(
        [f"### GitHub Event `{event_name or kind}` - {repo}", f"Ref: `{_short_ref(env.get('GITHUB_REF', ''))}`"],
        buttons=[("Repository", repo_url)],
    )


def send_webhook(webhook_url, payload):
    url = with_components_url(webhook_url)
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "HammerPorter-GitHubBot/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Discord webhook HTTP {exc.code}: {body[:300]}") from exc


def main():
    parser = argparse.ArgumentParser(description="Send GitHub event notification to Discord.")
    parser.add_argument("--kind", default="auto", choices=("auto", "ci", "release"))
    parser.add_argument("--status", default="")
    parser.add_argument("--tag", default="")
    parser.add_argument("--version", default="")
    parser.add_argument("--zip-name", default="")
    parser.add_argument("--notes-file", default="")
    args = parser.parse_args()

    webhook_url = os.environ.get("DISCORD_WEBHOOK", "").strip()
    if not webhook_url:
        print("DISCORD_WEBHOOK not set; skipping notification")
        return 0

    event = {}
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")
    if event_path and os.path.isfile(event_path):
        with open(event_path, "r", encoding="utf-8") as f:
            event = json.load(f)

    notes = ""
    if args.notes_file and os.path.isfile(args.notes_file):
        with open(args.notes_file, "r", encoding="utf-8") as f:
            notes = f.read()

    payload = build_event_payload(
        os.environ.get("GITHUB_EVENT_NAME", ""),
        event,
        os.environ,
        kind=args.kind,
        status=args.status,
        tag=args.tag,
        version=args.version,
        zip_name=args.zip_name,
        release_notes=notes,
    )
    status = send_webhook(webhook_url, payload)
    print(f"Sent Discord Components V2 notification (HTTP {status})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
