"""Untrusted text is unwrapped in exactly one place: the quarantine tier's prompt (invariant 2)."""

import ast
from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[2] / "packages"
UNWRAP = "text_for_quarantine"
ALLOWED = {("orvane/cognition/client.py", "_quarantine_messages")}


class UnwrapFinder(ast.NodeVisitor):
    """Records the innermost enclosing function of every mention of the unwrapping method."""

    def __init__(self, module: str) -> None:
        self.module = module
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
        if node.attr == UNWRAP:
            self.sites.add((self.module, self.scope[-1]))
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if node.value == UNWRAP:
            self.sites.add((self.module, self.scope[-1]))


def unwrap_sites() -> set[tuple[str, str]]:
    sites: set[tuple[str, str]] = set()
    for path in PACKAGES.rglob("*.py"):
        finder = UnwrapFinder(path.relative_to(PACKAGES).as_posix())
        finder.visit(ast.parse(path.read_text(encoding="utf-8")))
        sites |= finder.sites
    return sites


def test_untrusted_text_is_unwrapped_only_for_the_quarantine_prompt():
    assert unwrap_sites() == ALLOWED


def test_the_finder_sees_attribute_and_dynamic_access():
    source = (
        "def leak(part):\n"
        "    getattr(part, 'text_for_quarantine')\n"
        "    part.text_for_quarantine()\n"
    )
    finder = UnwrapFinder("x.py")
    finder.visit(ast.parse(source))
    assert finder.sites == {("x.py", "leak")}
