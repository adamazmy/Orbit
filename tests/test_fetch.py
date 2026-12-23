"""Fetcher URL building: no network."""

from orbit.fetch import build_url


def test_url_without_params_is_used_exactly():
    url = "https://example.com/_site/search?v=attorney&p=305&p=306&html"
    assert build_url(url) == url
    assert build_url(url, {}) == url


def test_params_are_added_to_an_existing_query():
    url = build_url("https://example.com/search?v=attorney", {"f": 25, "s": 100})
    assert url == "https://example.com/search?v=attorney&f=25&s=100"


def test_list_params_repeat_the_key():
    url = build_url("https://example.com/search", {"p": ["305", "306"]})
    assert url == "https://example.com/search?p=305&p=306"


def test_post_sends_an_empty_body_after_checking_robots(tmp_path):
    import httpx

    from orbit.fetch import Fetcher

    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
        return httpx.Response(200, json={"ok": True})

    with Fetcher(
        "OrbitBot/test", run_id=1, cache_root=tmp_path, min_delay=0
    ) as fetcher:
        fetcher.client = httpx.Client(
            transport=httpx.MockTransport(handler),
            headers={"User-Agent": "OrbitBot/test"},
        )
        response = fetcher.post("firm", "https://example.com/api/lawyers", {"page": 2})

    assert response.json() == {"ok": True}
    robots, post = seen
    assert robots.url.path == "/robots.txt"
    assert post.method == "POST" and post.content == b""
    assert str(post.url) == "https://example.com/api/lawyers?page=2"
    assert any(tmp_path.rglob("*"))  # the response was cached


def test_post_json_sends_extra_headers_but_never_logs_them(tmp_path):
    import httpx

    from orbit.fetch import Fetcher

    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, json={"ok": True})

    with Fetcher(
        "OrbitBot/test", run_id=1, cache_root=tmp_path, min_delay=0
    ) as fetcher:
        fetcher.client = httpx.Client(transport=httpx.MockTransport(handler))
        fetcher.post_json(
            "firm",
            "https://search.example.com/rest",
            {"q": ""},
            robots_gate_url="https://firm.example.com/people",
            headers={"Authorization": "Bearer secret-token"},
        )

    robots, post = seen
    assert robots.url.host == "firm.example.com"  # gated on the firm's own robots.txt
    assert post.headers["Authorization"] == "Bearer secret-token"
    cached = "".join(p.read_text() for p in tmp_path.rglob("*") if p.is_file())
    assert "secret-token" not in cached


def test_post_form_sends_form_fields_after_robots(tmp_path):
    import httpx

    from orbit.fetch import Fetcher

    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /search/\n")
        return httpx.Response(200, json={"total": 0})

    with Fetcher(
        "OrbitBot/test", run_id=1, cache_root=tmp_path, min_delay=0
    ) as fetcher:
        fetcher.client = httpx.Client(transport=httpx.MockTransport(handler))
        fetcher.post_form(
            "firm", "https://example.com/?ajax=refresh", {"wpgb": "{}"}, {"_t": "p"}
        )

    robots, post = seen
    assert robots.url.path == "/robots.txt"
    assert post.method == "POST" and post.content == b"wpgb=%7B%7D"
    assert str(post.url) == "https://example.com/?ajax=refresh&_t=p"
