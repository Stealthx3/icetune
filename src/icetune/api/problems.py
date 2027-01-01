# SPDX-License-Identifier: GPL-3.0-or-later
"""Every error the client API sends: RFC 9457 documents with the contract's types."""
import math

from aiohttp import web

TYPES = {
    "invalid-request": (400, "The request doesn't fit the description"),
    "user-not-allowed": (400, "This token is for one user and can't name another"),
    "cursor-invalid": (400, "Not a cursor of this client and query"),
    "token-invalid": (401, "No valid token"),
    "scope-missing": (403, "The token doesn't allow this"),
    "not-found": (404, "Not found"),
    "method-not-allowed": (405, "This path doesn't have this method"),
    "no-source": (409, "The item has no source for now"),
    "item-gone": (410, "The item was removed for good"),
    "cursor-expired": (410, "The cursor has expired"),
    "stream-ended": (410, "The stream has ended"),
    "range-invalid": (416, "The range is outside the file"),
    "format-unavailable": (422, "This format isn't available"),
    "rate-limited": (429, "Too many requests"),
    "internal-error": (500, "A fault in IceTune"),
    "not-implemented": (501, "Not built in this version"),
    "source-failed": (502, "The source failed"),
    "register-full": (507, "IceTune's register is full"),
}


class Problem(Exception):
    def __init__(self, name: str, detail: str | None = None, *, retry_after: float | None = None,
                 source: str | None = None, occurrence: str | None = None, headers: dict | None = None):
        """`source` is the connector instance involved; `occurrence` names this one error in IceTune's log."""
        super().__init__(f"{name}: {detail}")
        self.name, self.status, self.headers = name, TYPES[name][0], dict(headers or {})
        self.document = {"type": f"urn:icetune:problem:{name}", "title": TYPES[name][1], "status": self.status}
        self.document |= {k: v for k, v in (("detail", detail), ("instance", occurrence),
                                            ("connector_instance", source)) if v}
        self.retry_after = retry_after
        if retry_after is not None:
            self.headers["Retry-After"] = str(min(86400, max(1, math.ceil(retry_after))))
        if name == "token-invalid":
            self.headers["WWW-Authenticate"] = "Bearer"

    def response(self) -> web.Response:
        return web.json_response(self.document, status=self.status, headers=self.headers,
                                 content_type="application/problem+json")
