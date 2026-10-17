"""Nothing reaches the network except through the egress gate (U14, ADR 0028).

An AST scan of every shipped module: building an HTTP client or transport, calling httpx's
request functions, opening raw TCP connections, or importing other HTTP libraries is allowed in
`egress_gate.py` alone. A new network path therefore cannot be added without this test failing.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GATE = Path("packages/orvane/glassbox/egress_gate.py")
NETWORK_ATTRIBUTES = {
    ("httpx", "Client"),
    ("httpx", "AsyncClient"),
    ("httpx", "HTTPTransport"),
    ("httpx", "AsyncHTTPTransport"),
    *(
        ("httpx", verb)
        for verb in (
            "get",
            "post",
            "put",
            "patch",
            "delete",
            "head",
            "options",
            "request",
            "stream",
        )
    ),
    ("socket", "create_connection"),
    ("asyncio", "open_connection"),
}
FORBIDDEN_IMPORTS = {
    "urllib.request",
    "http.client",
    "requests",
    "aiohttp",
    "urllib3",
    "httpcore",
    "playwright",
    "playwright.async_api",
}
BROWSER = Path("packages/orvane/online/browser.py")
"""The read-only browser: it may import Playwright because every request its pages make is put
to `egress_gate.admit` before it may go (4.5)."""
CLIENT_SUBCLASSES_ALLOWED = {
    # The model runtime's client: its network transport comes from `egress_gate.async_network`.
    (Path("packages/orvane/cognition/ollama.py"), "OllamaHttpClient"),
}


def _sources() -> list[Path]:
    found = sorted((ROOT / "packages").rglob("*.py")) + sorted((ROOT / "apps").rglob("*.py"))
    return [path for path in found if "/tests/" not in str(path)]


def _dotted(node: ast.expr) -> tuple[str, str] | None:
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return node.value.id, node.attr
    return None


def _offences(relative: Path, tree: ast.Module) -> list[str]:
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _dotted(node.func) in NETWORK_ATTRIBUTES:
            found.append(f"{relative}:{node.lineno} calls {'.'.join(_dotted(node.func) or ())}")
        if isinstance(node, ast.Import):
            found += [
                f"{relative}:{node.lineno} imports {alias.name}"
                for alias in node.names
                if alias.name in FORBIDDEN_IMPORTS
            ]
        if isinstance(node, ast.ImportFrom) and node.module in FORBIDDEN_IMPORTS:
            found.append(f"{relative}:{node.lineno} imports from {node.module}")
        if isinstance(node, ast.ImportFrom) and node.module == "httpx":
            names = {alias.name for alias in node.names}
            if names & {name for _, name in NETWORK_ATTRIBUTES}:
                found.append(f"{relative}:{node.lineno} imports network names from httpx")
        if isinstance(node, ast.ClassDef):
            bases = {_dotted(base) for base in node.bases}
            if (
                bases & {("httpx", "Client"), ("httpx", "AsyncClient")}
                and (
                    relative,
                    node.name,
                )
                not in CLIENT_SUBCLASSES_ALLOWED
            ):
                found.append(f"{relative}:{node.lineno} subclasses an httpx client")
    return found


def test_only_the_egress_gate_opens_network_connections() -> None:
    offences: list[str] = []
    for source in _sources():
        relative = source.relative_to(ROOT)
        if relative == GATE:
            continue
        if relative == BROWSER:
            assert "await admit(" in source.read_text(encoding="utf-8")
            continue
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(relative))
        offences += _offences(relative, tree)

    assert offences == [], "network access outside the egress gate:\n" + "\n".join(offences)


def test_the_scan_catches_what_it_forbids() -> None:
    planted = ast.parse(
        "import requests\n"
        "import httpx\n"
        "from httpx import Client\n"
        "httpx.get('https://example.com')\n"
        "httpx.AsyncClient()\n"
        "class Sneaky(httpx.Client): ...\n"
    )

    assert len(_offences(Path("planted.py"), planted)) == 5


def test_the_allowed_client_takes_its_network_from_the_gate() -> None:
    source = (ROOT / "packages/orvane/cognition/ollama.py").read_text(encoding="utf-8")

    assert "async_network(Purpose.LOCAL_MODEL" in source
