"""Untrusted text is unwrapped in exactly one place: the quarantine tier's prompt (invariant 2)."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCES = (ROOT / "packages", ROOT / "apps")
UNWRAP = "text_for_quarantine"
PRIVATE_FIELDS = frozenset({"_untrusted_text", "_untrusted_source"})
DEFINING_MODULE = "packages/orvane/cognition/messages.py"
ALLOWED = {("packages/orvane/cognition/client.py", "_quarantine_messages")}


class UnwrapFinder(ast.NodeVisitor):
    """Records the innermost enclosing function of every way to reach untrusted text.

    That is the unwrapping method, by attribute or by name, and, outside the module defining
    `UntrustedText`, its private fields.
    """

    def __init__(self, module: str) -> None:
        self.module = module
        self.watched = {UNWRAP} | (PRIVATE_FIELDS if module != DEFINING_MODULE else set())
        self.scope = ["<module>"]
        self.sites: set[tuple[str, str]] = set()

    def _enter(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._enter(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._enter(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr in self.watched:
            self.sites.add((self.module, self.scope[-1]))
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if node.value in self.watched:
            self.sites.add((self.module, self.scope[-1]))


def unwrap_sites() -> set[tuple[str, str]]:
    sites: set[tuple[str, str]] = set()
    for source in SOURCES:
        for path in source.rglob("*.py"):
            finder = UnwrapFinder(path.relative_to(ROOT).as_posix())
            finder.visit(ast.parse(path.read_text(encoding="utf-8")))
            sites |= finder.sites
    return sites


def test_untrusted_text_is_unwrapped_only_for_the_quarantine_prompt():
    assert unwrap_sites() == ALLOWED


def test_the_finder_sees_the_method_by_attribute_and_by_name():
    source = (
        "def leak(part):\n"
        "    getattr(part, 'text_for_quarantine')\n"
        "    part.text_for_quarantine()\n"
    )
    finder = UnwrapFinder("packages/x.py")
    finder.visit(ast.parse(source))
    assert finder.sites == {("packages/x.py", "leak")}


def test_the_finder_sees_private_fields_outside_their_module():
    source = (
        "async def peek(part):\n"
        "    return part._untrusted_text, getattr(part, '_untrusted_source')\n"
    )
    finder = UnwrapFinder("apps/daemon/x.py")
    finder.visit(ast.parse(source))
    assert finder.sites == {("apps/daemon/x.py", "peek")}
    inside = UnwrapFinder(DEFINING_MODULE)
    inside.visit(ast.parse(source))
    assert inside.sites == set()
