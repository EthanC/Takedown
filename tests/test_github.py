import json
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime

import pytest

from takedown.errors import FetchError, PayloadError
from takedown.github import API_VERSION, GitHub
from tests.conftest import Exchange, LoopbackServer, Reply

type Serve = Callable[[Callable[[Exchange], Reply]], LoopbackServer]


def as_json(value: object) -> Reply:
    return Reply(body=json.dumps(value).encode())


def tree(
    sha: str, entries: list[tuple[str, str, str]], *, truncated: bool = False
) -> Reply:
    return as_json(
        {
            "sha": sha,
            "truncated": truncated,
            "tree": [
                {"path": p, "type": t, "sha": s, "mode": "100644"}
                for p, t, s in entries
            ],
        }
    )


HEAD: Reply = as_json(
    {
        "sha": "c0ffee",
        "commit": {
            "tree": {"sha": "t1"},
            "committer": {"date": "2026-12-03T21:45:27Z"},
        },
    }
)


def client(server: LoopbackServer, token: str | None = None) -> GitHub:
    return GitHub(
        "github/dmca",
        token=token,
        api_url=f"{server.url}/api",
        raw_url=f"{server.url}/raw",
        retries=0,
    )


def test_head_and_headers(serve: Serve) -> None:
    server = serve(
        lambda _: as_json(
            {
                "sha": "c1",
                "commit": {
                    "tree": {"sha": "t1"},
                    "committer": {"date": "2026-12-03T21:45:27Z"},
                },
            }
        )
    )

    with client(server, token="ghp_secret") as github:
        head = github.head()

    assert (head.sha, head.tree_sha) == ("c1", "t1")
    (exchange,) = server.exchanges
    assert exchange.path == "/api/repos/github/dmca/commits/HEAD"
    assert exchange.headers["user-agent"].startswith("Takedown/")
    assert exchange.headers["accept"] == "application/vnd.github+json"
    assert exchange.headers["x-github-api-version"] == API_VERSION
    assert exchange.headers["authorization"] == "Bearer ghp_secret"
    assert github.requests == 1


def test_token_is_not_sent_to_the_raw_host(serve: Serve) -> None:
    server = serve(lambda _: Reply(body="café notice".encode()))

    with client(server, token="ghp_secret") as github:
        body = github.raw("2021/05/2021-05-12-café notice. md", "c1")

    assert body == "café notice"
    (exchange,) = server.exchanges
    assert "authorization" not in exchange.headers
    assert (
        exchange.path
        == "/raw/github/dmca/c1/2021/05/2021-05-12-caf%C3%A9%20notice.%20md"
    )
    assert github.requests == 0, "the raw host does not count against the API limit"


def test_no_authorization_without_token(serve: Serve) -> None:
    server = serve(lambda _: tree("t1", []))

    with client(server) as github:
        github.tree("t1")

    assert "authorization" not in server.exchanges[0].headers


def test_walk_in_one_request(serve: Serve) -> None:
    server = serve(
        lambda _: tree(
            "t1",
            [("01", "tree", "d1"), ("01/a.md", "blob", "b1"), ("m", "commit", "x")],
        )
    )

    with client(server) as github:
        entries = github.walk("t1", "2026")

    assert [(e.path, e.kind) for e in entries] == [
        ("2026/01", "tree"),
        ("2026/01/a.md", "blob"),
    ], "submodules are skipped"
    assert server.exchanges[0].path == "/api/repos/github/dmca/git/trees/t1?recursive=1"


def test_truncated_listing_falls_back_to_each_directory(serve: Serve) -> None:
    def route(exchange: Exchange) -> Reply:
        match exchange.path:
            case "/api/repos/github/dmca/git/trees/root?recursive=1":
                return tree("root", [("2026", "tree", "y")], truncated=True)
            case "/api/repos/github/dmca/git/trees/root":
                return tree("root", [("2026", "tree", "y"), ("README.md", "blob", "r")])
            case "/api/repos/github/dmca/git/trees/y?recursive=1":
                return tree("y", [("01", "tree", "m"), ("01/a.md", "blob", "b")])
            case _:
                return Reply(status=404)

    server = serve(route)

    with client(server) as github:
        entries = github.walk("root")

    assert [(e.path, e.kind, e.sha) for e in entries] == [
        ("2026", "tree", "y"),
        ("2026/01", "tree", "m"),
        ("2026/01/a.md", "blob", "b"),
        ("README.md", "blob", "r"),
    ]
    assert github.requests == 3


def test_published_at(serve: Serve) -> None:
    server = serve(
        lambda _: as_json(
            [{"sha": "c0", "commit": {"committer": {"date": "2026-12-03T21:45:27Z"}}}]
        )
    )

    with client(server) as github:
        published = github.published_at("2026/12/a b.md", "c1")

    assert published == datetime(2026, 12, 3, 21, 45, 27, tzinfo=UTC)
    path = server.exchanges[0].path
    assert path.startswith("/api/repos/github/dmca/commits?")
    assert "path=2026%2F12%2Fa+b.md" in path or "path=2026/12/a%20b.md" in path
    assert "sha=c1" in path
    assert "per_page=1" in path


def test_published_at_without_commits(serve: Serve) -> None:
    server = serve(lambda _: as_json([]))

    with client(server) as github, pytest.raises(PayloadError):
        github.published_at("a.md", "c1")


def test_unexpected_payload(serve: Serve) -> None:
    server = serve(lambda _: as_json({"message": "nope"}))

    with client(server) as github, pytest.raises(PayloadError, match="unexpected"):
        github.head()


def test_http_error(serve: Serve) -> None:
    server = serve(lambda _: Reply(status=502))

    with (
        client(server, token="ghp_secret") as github,
        pytest.raises(FetchError) as info,
    ):
        github.head()

    assert info.value.status == 502
    assert "ghp_secret" not in str(info.value)


def test_rate_limit_is_explained(serve: Serve) -> None:
    server = serve(
        lambda _: Reply(
            status=403,
            headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1796333327"},
        )
    )

    with client(server) as github, pytest.raises(FetchError, match="rate limit"):
        github.head()


def test_unreachable() -> None:
    github = GitHub("github/dmca", api_url="http://127.0.0.1:9", retries=0)

    with github, pytest.raises(FetchError) as info:
        github.head()

    assert info.value.unavailable


@pytest.mark.parametrize(
    ("reply", "unavailable"),
    [
        (Reply(status=503), True),
        (Reply(status=403, headers={"x-ratelimit-remaining": "0"}), True),
        (Reply(status=429, headers={"retry-after": "3600"}), True),
        (Reply(status=404), False),
        (Reply(status=401), False),
        (Reply(status=403, headers={"x-ratelimit-remaining": "42"}), False),
    ],
)
def test_unavailable_is_flagged(
    serve: Serve,
    reply: Reply,
    unavailable: bool,  # noqa: FBT001
) -> None:
    server = serve(lambda _: reply)

    with client(server) as github, pytest.raises(FetchError) as info:
        github.head()

    assert info.value.unavailable is unavailable


@pytest.mark.parametrize(
    ("headers", "status", "wait"),
    [
        ({"retry-after": "2"}, 403, 2),
        ({"retry-after": "5"}, 429, 5),
        ({}, 429, 60),
    ],
)
def test_secondary_rate_limit_is_waited_out(
    serve: Serve, headers: dict[str, str], status: int, wait: int
) -> None:
    replies = iter([Reply(status=status, headers=headers), HEAD])
    server = serve(lambda _: next(replies))
    waits: list[float] = []

    with client(server) as github:
        github.sleep = waits.append
        head = github.head()

    assert head.sha == "c0ffee"
    assert waits == [wait]
    assert github.requests == 1, "a retry is not another API request"


def test_secondary_rate_limit_gives_up(serve: Serve) -> None:
    server = serve(lambda _: Reply(status=429, headers={"retry-after": "1"}))
    waits: list[float] = []

    with client(server) as github:
        github.sleep = waits.append

        with pytest.raises(FetchError) as info:
            github.head()

    assert waits == [1, 1]
    assert "secondary rate limit" in str(info.value)
    assert len(server.exchanges) == 3


def test_long_secondary_rate_limit_is_not_waited_out(serve: Serve) -> None:
    server = serve(lambda _: Reply(status=403, headers={"retry-after": "600"}))
    waits: list[float] = []

    with client(server) as github:
        github.sleep = waits.append

        with pytest.raises(FetchError, match="600 seconds"):
            github.head()

    assert waits == []


def test_secondary_rate_limit_without_retry_after_is_read_from_the_body(
    serve: Serve,
) -> None:
    limited: Reply = as_json(
        {
            "message": "You have exceeded a secondary rate limit. Please wait.",
            "documentation_url": "https://docs.example/rest#about-secondary-rate-limits",
        }
    )
    limited.status = 403
    limited.headers["x-ratelimit-remaining"] = "37"
    replies: Iterator[Reply] = iter([limited, limited, limited])
    server: LoopbackServer = serve(lambda _: next(replies))
    waits: list[float] = []

    with client(server) as github:
        github.sleep = waits.append

        with pytest.raises(FetchError, match="secondary rate limit") as info:
            github.head()

    assert waits == [60, 60]
    assert info.value.unavailable


def test_forbidden_for_another_reason_is_not_a_rate_limit(serve: Serve) -> None:
    refused: Reply = as_json(
        {"message": "Resource not accessible by personal access token"}
    )
    refused.status = 403
    server: LoopbackServer = serve(lambda _: refused)
    waits: list[float] = []

    with client(server) as github:
        github.sleep = waits.append

        with pytest.raises(FetchError) as info:
            github.head()

    assert waits == []
    assert not info.value.unavailable


def test_retry_after_on_a_server_error_is_not_slept_through(
    serve: Serve, monkeypatch: pytest.MonkeyPatch
) -> None:
    server: LoopbackServer = serve(
        lambda _: Reply(status=503, headers={"retry-after": "3600"})
    )
    waits: list[float] = []
    monkeypatch.setattr(time, "sleep", waits.append)
    github: GitHub = GitHub("github/dmca", api_url=f"{server.url}/api", retries=1)

    with github, pytest.raises(FetchError) as info:
        github.head()

    assert info.value.unavailable
    assert len(server.exchanges) == 2, "retried once"
    assert all(wait <= 31 for wait in waits), "backoff, not Retry-After"


def test_notice_url_is_encoded() -> None:
    github = GitHub("github/dmca")

    assert github.notice_url("2026/12/a b.md", "c1") == (
        "https://github.com/github/dmca/blob/c1/2026/12/a%20b.md"
    )
