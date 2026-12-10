"""The issue per component of a red ontology bump, in the platform-ontology (barte-ai-services/.github#130; ADR-0060).

ontology-bump-issue.yml runs this on `repository_dispatch` in the platform-ontology, where its own token can write issues
(the argos-by-ahrena app that opens the bump pull requests cannot). The dispatch comes from ontology_bump_alert.py.

  - a red of a component: one issue per component, found by its label and a marker in its body, never duplicated. A red of a
    head not counted yet adds one to the counter, rewrites the body (component, version, link of the failed check) and
    reopens the issue when it was closed. The same head sent twice counts once.
  - a green of a component: the open issue is closed. It keeps its counter: the next red of the component reopens it and
    keeps counting, so the total of reds of a component can be read at any time (`Vermelhos contados` in the body, and one
    comment per red, with the version, the head and the link).

The payload of the dispatch is data: whoever can write the repository can send one. Every field is checked against a pattern
before it is written anywhere, and the check name is made safe for Markdown.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass


import ontology_bump_forge as bf
from ontology_bump_alert import COMPONENT, EVENT_GREEN, EVENT_RED, LABEL, TARGET, UNKNOWN_VERSION, Json, safe_url, sanitize

ISSUE_TYPE = "Task"
EXTRA_LABELS = ("dependencies",)
STATE_MARKER = re.compile(r"<!-- ontology-bump-issue (\{[^<>]*\}) -->")
VERSION = re.compile(r"\d+\.\d+\.\d+")
HEAD = re.compile(r"[0-9a-f]{40}")


class EventError(Exception):
    """A dispatch that is not one of ours, or an input the script refuses: exit 2."""


@dataclass(frozen=True)
class Event:
    kind: str
    component: str
    version: str
    head: str
    pr_url: str
    check: str
    url: str


@dataclass(frozen=True)
class Counter:
    count: int
    last: str


def parse_event(event_type: str, text: str) -> Event:
    kind = {EVENT_RED: "red", EVENT_GREEN: "green"}.get(event_type)
    try:
        data = json.loads(text)
        component, version, head = data["component"], data["version"], data["head"]
    except (ValueError, TypeError, KeyError) as error:
        raise EventError("the payload of the dispatch is not one of ours") from error
    valid = kind and isinstance(component, str) and COMPONENT.fullmatch(component) and isinstance(head, str) and HEAD.fullmatch(head)
    if not valid or not isinstance(version, str) or not (VERSION.fullmatch(version) or version == UNKNOWN_VERSION):
        raise EventError("the payload of the dispatch is not one of ours")
    pr_url, url = safe_url(data.get("pr_url")), safe_url(data.get("url"))
    if kind == "red" and not pr_url:
        raise EventError("the payload of the dispatch is not one of ours")
    return Event(str(kind), component, version, head, pr_url, sanitize(data.get("check", "")), url)


# --- the issue (#130) -----------------------------------------------------------------------------------------


def check_text(event: Event) -> str:
    """The failed check as Markdown: a link when it has one, else the name as a code span (a name is never bare text)."""
    return f"[`{event.check}`]({event.url})" if event.url else f"`{event.check}`"


def title_for(component: str) -> str:
    return f"Bump da ontologia vermelho: {component}"


def render_body(event: Event, counter: Counter, last_check: str, resolved: bool) -> str:
    marker = json.dumps({"component": event.component, "count": counter.count, "last": counter.last}, separators=(",", ":"))
    status = "resolvido (o último bump ficou verde)" if resolved else "vermelho"
    return (
        f"- **Componente:** `{event.component}`\n"
        f"- **Versão da ontologia do bump:** {event.version}\n"
        f"- **Estado:** {status}\n"
        f"- **Vermelhos contados:** {counter.count}\n"
        f"- **PR do bump:** {event.pr_url}\n"
        f"- **Último check vermelho:** {last_check}\n\n"
        "Uma pessoa corrige: nenhum agente corrige o bump sozinho (ADR-0060). Cada vermelho do componente soma um ao contador; "
        "o verde seguinte fecha esta issue, e o próximo vermelho a reabre. A história de cada vermelho está nos comentários.\n\n"
        f"<!-- ontology-bump-issue {marker} -->"
    )


def marker_of(issue: Json) -> Json:
    """The state a run wrote in the body of the issue; empty when there is none or a person edited it into something unreadable."""
    match = STATE_MARKER.search(str(issue.get("body") or ""))
    try:
        data = json.loads(match.group(1)) if match else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def last_check_of(issue: Json) -> str:
    """The last red check as the issue shows it, so the green that closes the issue keeps the link of the red."""
    match = re.search(r"- \*\*Último check vermelho:\*\* (.+)", str(issue.get("body") or ""))
    return match.group(1) if match else "-"


def counter_of(issue: Json) -> Counter:
    data = marker_of(issue)
    count = data.get("count")
    return Counter(count if isinstance(count, int) and count >= 0 else 0, str(data.get("last", "")))


def find_issue(forge: bf.Forge, component: str) -> Json | None:
    """The one issue of the component, open or closed: by the label, then by the component in the marker of the body."""
    for issue in forge.pages(f"/repos/{TARGET}/issues?labels={bf.quote(LABEL)}&state=all"):
        if "pull_request" not in issue and marker_of(issue).get("component") == component:
            found: Json = issue
            return found
    return None


def comment_for(event: Event, counter: Counter) -> str:
    short = event.head[:7]
    if event.kind == "green":
        return f"Verde: o bump da ontologia para {event.version} passou em `{short}` ({event.pr_url}). Issue fechada."
    return f"Vermelho {counter.count}: versão {event.version}, `{short}`, {check_text(event)} ({event.pr_url})."


def track_red(forge: bf.Forge, event: Event) -> str:
    issue = find_issue(forge, event.component)
    before = counter_of(issue) if issue else Counter(0, "")
    if issue and issue["state"] == "open" and before.last == event.head:
        return f"#{issue['number']}: this red was already counted"
    after = Counter(before.count + 1, event.head)
    body = render_body(event, after, check_text(event), resolved=False)
    if issue:
        forge.call("PATCH", f"/repos/{TARGET}/issues/{issue['number']}", {"state": "open", "title": title_for(event.component), "body": body})
        number = issue["number"]
    else:
        labels = [LABEL, *EXTRA_LABELS]
        number = forge.call("POST", f"/repos/{TARGET}/issues", {"title": title_for(event.component), "body": body, "labels": labels, "type": ISSUE_TYPE})["number"]
    forge.call("POST", f"/repos/{TARGET}/issues/{number}/comments", {"body": comment_for(event, after)})
    return f"#{number}: red {after.count} of {event.component}"


def track_green(forge: bf.Forge, event: Event) -> str:
    issue = find_issue(forge, event.component)
    if not issue or issue["state"] != "open":
        return f"{event.component}: no open issue to close"
    kept = Counter(counter_of(issue).count, "")
    forge.call("PATCH", f"/repos/{TARGET}/issues/{issue['number']}", {"state": "closed", "state_reason": "completed", "body": render_body(event, kept, last_check_of(issue), resolved=True)})
    forge.call("POST", f"/repos/{TARGET}/issues/{issue['number']}/comments", {"body": comment_for(event, kept)})
    return f"#{issue['number']}: closed"


def track(forge: bf.Forge, event: Event) -> str:
    return track_red(forge, event) if event.kind == "red" else track_green(forge, event)


def main(argv: Sequence[str] | None = None, opener: bf.Opener | None = None, env: Mapping[str, str] | None = None) -> int:
    environ = os.environ if env is None else env
    try:
        if environ.get("REPOSITORY") != TARGET:
            raise EventError("this script files issues only in the platform-ontology")
        if not environ.get("GH_TOKEN"):
            raise EventError("GH_TOKEN is not in the environment")
        event = parse_event(environ.get("EVENT_TYPE", ""), environ.get("PAYLOAD", ""))
        print(track(bf.Forge(environ["GH_TOKEN"], opener), event))
        return 0
    except (EventError, bf.ForgeError) as error:
        print(f"::error::{error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
