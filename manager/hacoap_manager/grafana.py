"""Grafana inside the app, under /grafana/: the app passes each request to Grafana on this computer
(monitoring/install.sh: listening on 127.0.0.1 only, served from /grafana/) and tells it who is
asking. Grafana trusts that (its auth proxy, from 127.0.0.1 only), so whoever may use the app may use
Grafana, without signing in again: this computer and signed-in devices. Dashboard links may not.

What crosses: the request's method, path, query and body; its headers but the hop-by-hop ones, the
app's own cookie, and any user header a browser sent (only the app says who's asking); Grafana's
answer as it comes (streamed). Origin and Referer are left out: the app checks them itself (a change
must come from its own page), and Grafana would compare them with its own address instead.
"""

import time
from urllib.parse import urlsplit

import httpx
from fastapi.responses import Response, StreamingResponse
from starlette.background import BackgroundTask

from . import remote

PREFIX = "/grafana"
USER_HEADER = "X-WEBAUTH-USER"
USER = "admin"            # Grafana's admin user: the app's users are the fleet's owner
HEALTH_EVERY_S = 60

HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
              "transfer-encoding", "upgrade"}
NOT_SENT = HOP_BY_HOP | {"host", "content-length", "origin", "referer", USER_HEADER.lower()}
NOT_RETURNED = HOP_BY_HOP | {"content-length"}


class GrafanaProxy:
    def __init__(self, url):
        self.url = url.rstrip("/")
        self._client = None
        self._checked = 0.0
        self._available = False

    def client(self):
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=5.0), follow_redirects=False)
        return self._client

    async def close(self):
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def available(self):
        """Whether Grafana answers on this computer (asked at most every HEALTH_EVERY_S)."""
        if not self.url:
            return False
        now = time.monotonic()
        if now - self._checked >= HEALTH_EVERY_S:
            self._checked = now
            try:
                response = await self.client().get(f"{self.url}{PREFIX}/api/health", timeout=3.0)
                self._available = response.status_code == 200
            except httpx.HTTPError:
                self._available = False
        return self._available

    def _location(self, value):
        """A redirect to Grafana's own address, as a path under the app's."""
        for base in (self.url, "http://localhost:3000", "http://127.0.0.1:3000"):
            if value.startswith(base + "/"):
                return value[len(base):]
        return value

    async def forward(self, request, rest):
        headers = [(key, value) for key, value in request.headers.items() if key.lower() not in NOT_SENT and key.lower() != "cookie"]
        cookies = "; ".join(f"{name}={value}" for name, value in request.cookies.items() if name != remote.COOKIE)
        if cookies:
            headers.append(("cookie", cookies))
        headers.append((USER_HEADER, USER))
        url = f"{self.url}{PREFIX}/{rest}"
        if request.url.query:
            url += f"?{request.url.query}"
        body = await request.body() if request.method not in ("GET", "HEAD") else None
        client = self.client()
        try:
            upstream = await client.send(client.build_request(request.method, url, headers=headers, content=body), stream=True)
        except httpx.HTTPError:
            return Response("Grafana doesn't answer on this computer (is it installed? monitoring/install.sh)",
                            status_code=502, media_type="text/plain")
        returned = [(key, value) for key, value in upstream.headers.multi_items() if key.lower() not in NOT_RETURNED]
        returned = [(key, self._location(value) if key.lower() == "location" else value) for key, value in returned]
        async def body():
            if upstream.is_stream_consumed:   # an answer read already (made in memory)
                yield upstream.content
                return
            async for chunk in upstream.aiter_raw():   # as it comes, still compressed if it was
                yield chunk

        response = StreamingResponse(body(), status_code=upstream.status_code, background=BackgroundTask(upstream.aclose))
        for key, value in returned:
            response.raw_headers.append((key.lower().encode("latin-1"), value.encode("latin-1")))
        return response


def same_origin(request):
    """Whether a change comes from the app's own page: its Origin (or Referer) names the address the
    request came to. Against another site's page in the same browser sending one."""
    host = (request.headers.get("host") or "").lower()
    source = request.headers.get("origin") or request.headers.get("referer") or ""
    if not host or not source:
        return False
    return urlsplit(source).netloc.lower() == host
