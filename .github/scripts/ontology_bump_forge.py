"""A small client of the GitHub REST API for the ontology bump alert (barte-ai-services/.github#130).

The token travels in the Authorization header of a request, never in a URL, an argument or a message: a failure names
the method, the path and the status, and nothing else. The opener is urllib's `urlopen` or a test fake.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

API = "https://api.github.com"
PAGE_SIZE = 100
MAX_PAGES = 5  # a bounded read: the alert never loops on a long list (#130)
TIMEOUT = 30  # seconds a call waits on the forge before it fails (#130)

# reason: the opener is urllib's `urlopen` or a test fake; both are called with a Request and a timeout and return a context manager (#130)
Opener = Callable[..., Any]
# A JSON document from the forge: its shape is checked where each field is read (#130).
Json = Any


class ForgeError(Exception):
    """A call the forge refused or could not answer. `status` is the HTTP status, or None for a network failure."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class Forge:
    def __init__(self, token: str, opener: Opener | None = None, api: str = API) -> None:
        self._token = token
        self._opener = opener or urllib.request.urlopen
        self._api = api

    # reason: the body of a forge answer is JSON, untyped by design (#130)
    def call(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        data = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(f"{self._api}{path}", data=data, method=method)
        request.add_unredirected_header("Authorization", f"Bearer {self._token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with self._opener(request, timeout=TIMEOUT) as response:
                raw = response.read()
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            raise ForgeError(f"{method} {path.split('?', 1)[0]} ({error.code})", error.code) from None
        except (OSError, ValueError) as error:
            raise ForgeError(f"{method} {path.split('?', 1)[0]} ({type(error).__name__})") from None

    # reason: the items of a forge list are JSON, untyped by design (#130)
    def pages(self, path: str, key: str | None = None) -> list[Any]:
        """The items of a list, `key` naming the field that holds them when the answer is an object, at most MAX_PAGES pages."""
        items: list[Json] = []
        joiner = "&" if "?" in path else "?"
        for page in range(1, MAX_PAGES + 1):
            answer = self.call("GET", f"{path}{joiner}per_page={PAGE_SIZE}&page={page}")
            chunk = answer[key] if key else answer
            items.extend(chunk)
            if len(chunk) < PAGE_SIZE:
                break
        return items


def quote(text: str) -> str:
    """A name inside a path segment (a label such as `ontology-bump:red`)."""
    return urllib.parse.quote(text, safe="")
