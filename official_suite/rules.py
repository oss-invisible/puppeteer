"""Which tests of the upstream suite do not apply to this package. A rule reads the source of a test file; no test is named here.

A test that a rule matches runs on neither side, is in neither list, and the verdict prints it by name with the rule. Changing a rule
changes LISTS of judge.py: stock runs again.
"""
import ast

#: rule -> why such a test says nothing about this package
RULES = {
    "internal-name": "the body uses a name that the file imports from a module of pyppeteer and that is not in pyppeteer's API: "
                     "not a name of `pyppeteer` itself, not an exception of pyppeteer.errors, not a class of the API reference",
    "private-attribute": "the body reads an attribute whose name starts with `_` of an object other than the test itself: private",
}
#: the classes of pyppeteer's API reference (docs/reference.rst at the pinned commit)
API_CLASSES = ("Browser", "BrowserContext", "Page", "Worker", "Keyboard", "Mouse", "Tracing", "Dialog", "ConsoleMessage", "Frame",
               "ExecutionContext", "JSHandle", "ElementHandle", "Request", "Response", "Target", "CDPSession", "Coverage")
#: helpers of the test bench: they say where the test runs, they are not the client under test
BENCH = ("get_free_port", "current_platform")


def internal_names(tree) -> set:
    """The names a file imports from a module of pyppeteer that are not in its API."""
    return {alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and not node.level and (node.module or "").startswith("pyppeteer.")
            and node.module != "pyppeteer.errors"
            for alias in node.names if alias.name not in API_CLASSES + BENCH}


def _rule(function, internal):
    nodes = [n for statement in function.body for n in ast.walk(statement)]
    if any(isinstance(n, ast.Name) and n.id in internal for n in nodes):
        return "internal-name"
    for node in nodes:
        if isinstance(node, ast.Attribute) and node.attr.startswith("_") and not node.attr.startswith("__"):
            if not (isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")):
                return "private-attribute"
    return None


def inapplicable(source: str) -> dict:
    """{`test` or `Class.test`: rule} of the tests of a file that a rule matches."""
    tree = ast.parse(source)
    internal, found = internal_names(tree), {}

    def visit(body, prefix):
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, prefix + node.name + ".")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                if rule := _rule(node, internal):
                    found[prefix + node.name] = rule

    visit(tree.body, "")
    return found
