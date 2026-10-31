"""The shipped server runs no git, no process and no model (task.md §1, docs/09-enforcement).

Branch state arrives only as a report the actor typed, and lands in `card_branches`
(docs/07, docs/09-external-work-services). Probing a repository for truth would be a
defect, so the rule is enforced twice: pyproject's lint select carries a comment saying
the server must not run git, and this test reads the shipped package to prove the claim.

The reading is **structural** (KBN-24). A token scan over the package's *text* cannot
tell a call from a sentence about a call: it reported a docstring that says a module
starts none as the server having learned to start one, and the producer of KBN-12
answered by rewording honest prose to satisfy a guard that had nothing to do with its
code (commit a5ce379, "One finding"). So the guard parses each shipped module with
`ast` and reports **capabilities**: an import that names a process or a git library, an
attribute chain that reaches one, a dynamic load whose literal module name is one, and
a string the module hands to `exec`/`eval`/`compile` — because a string a module
executes is code, not prose. Comments and docstrings are not in the AST, which is the
point: prose stops being evidence, in both directions.

The ten tokens of the old scan, and where each lives now — nothing was dropped:

| old token                    | new rule                                                     |
|------------------------------|--------------------------------------------------------------|
| `subprocess`                 | `FORBIDDEN_MODULES` root, plus a load of the bare name       |
| `GitPython`                  | `FORBIDDEN_MODULES` root — and `git` with it, the name that  |
|                              | import actually uses. The text scan caught `git` only inside |
|                              | `gitops`, so this half is stronger than before.              |
| `dulwich`, `pygit2`          | `FORBIDDEN_MODULES` root                                   |
| `os.system`, `os.fork`       | `FORBIDDEN_ATTRS` dotted name                                |
| `shutil.which`               | `FORBIDDEN_ATTRS` dotted name                                |
| `asyncio.create_subprocess*` | `FORBIDDEN_ATTRS`, both real spellings                       |
| `pty.`                       | `FORBIDDEN_MODULES` root — strictly stronger: `import pty` is |
|                              | now refused too, which the old text scan missed              |
| `Popen`                      | `FORBIDDEN_NAMES`: any load of that name, import or call     |

Imports are read more strictly than expressions. An import statement cannot name a
settings key, so a forbidden word anywhere in its dotted path is a dependency
(`import asyncio.subprocess`). A literal module name handed to `__import__` or
`import_module` is the same statement spelled as a string, and gets the same reading. In
an expression only the root counts, because the package legitimately carries
`settings.git.branch_prefix` — `core/config.py` defines a settings group named `git`, and
a guard that reported that field is a guard a developer would have to word around, which
is exactly the failure mode this card removes. A name
that merely *spells* a forbidden word (`subprocess_policy = False`) is a name, not a
reach; a name that *is* one, evaluated in Load position, is.

What the guard cannot see, and does not pretend to (KBN-28 measured the last two
spellings rather than inferring them): a module name *computed* at runtime
(`importlib.import_module(name)`, which `core/limits.py` legitimately does for the
tokenizer named by `KABANAI_TOKENIZER`); code assembled from string fragments; an
attribute reached through an object it cannot name; a string literal *stored under
a name* and handed to `exec` later (`SRC = "import subprocess"` then `exec(SRC)` —
the call's argument is a `Name`, and resolving what it holds would mean running
the module); and a loader reached through a binding (`LOADER = __import__` then
`LOADER("subprocess")` — the call site names a local, not the loader, and no set
of loader spellings can name every local a module may write). Those are a
dependency-allowlist problem, not a text problem; naming them here is the honest
version of the old scan's pretence that every occurrence was a use.

These lists are named constants, not settings: no operator tunes which libraries the
server may reach, so there is nothing for `projects.settings` to override (CLAUDE.md
"No magic numbers" covers operational constants; this one is the contract itself).
"""

import ast
from collections.abc import Mapping
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1] / "backend" / "kabanai"

#: Modules whose only sane use in the shipped package would be to execute something or
#: to open a repository. `git` is GitPython's import name; `GitPython` is the
#: distribution name and is kept so the mapping from the old token list stays auditable.
FORBIDDEN_MODULES: frozenset[str] = frozenset(
    {"subprocess", "GitPython", "git", "dulwich", "pygit2", "pty"}
)

#: A capability reached through a module the server does use. `os`, `shutil` and
#: `asyncio` are legitimate imports; these spellings of theirs are not. The `os`
#: half names that module's whole process-starting surface — `system`, `fork`,
#: `forkpty`, `popen`, `startfile`, the `exec` family, the `spawn` family and
#: `posix_spawn` — because the rule (task.md §1, docs/09) is that the server
#: process starts none (KBN-28 completed the set). `os.spawn*` is spelled out
#: rather than wildcased: this set matches dotted names exactly, so the family
#: is its eight real spellings.
FORBIDDEN_ATTRS: frozenset[str] = frozenset(
    {
        "os.system",
        "os.fork",
        "os.forkpty",
        "os.popen",
        "os.startfile",
        "os.execl",
        "os.execle",
        "os.execlp",
        "os.execlpe",
        "os.execv",
        "os.execve",
        "os.execvp",
        "os.execvpe",
        "os.posix_spawn",
        "os.posix_spawnp",
        "os.spawnl",
        "os.spawnle",
        "os.spawnlp",
        "os.spawnlpe",
        "os.spawnv",
        "os.spawnve",
        "os.spawnvp",
        "os.spawnvpe",
        "shutil.which",
        "asyncio.create_subprocess_exec",
        "asyncio.create_subprocess_shell",
    }
)

#: A name that spells the capability on its own, however it got into scope.
FORBIDDEN_NAMES: frozenset[str] = frozenset({"Popen"})

#: Calls that load a module by name, given as a string. The bare `import_module`
#: spelling is included: `from importlib import import_module` is a legitimate import,
#: so the call is where the capability appears, and a name in this package is not
#: allowed to be the one that hides it. The qualified spellings are in the set as
#: well (KBN-28): `builtins.__import__("subprocess")` and
#: `__builtins__.__import__("pygit2")` are the same call reached through the module
#: object, and only the dot kept a loader reached that way from reading as a name.
_LOADERS: frozenset[str] = frozenset(
    {
        "__import__",
        "builtins.__import__",
        "__builtins__.__import__",
        "importlib.import_module",
        "import_module",
    }
)

#: Calls that reach an attribute by name, given as a string.
_ATTR_REACH: frozenset[str] = frozenset({"getattr", "builtins.getattr", "operator.attrgetter"})

#: Calls that run a string as code. The source of such a call is scanned as code.
_COMPILED: frozenset[str] = frozenset({"exec", "eval", "compile", "builtins.exec", "builtins.eval"})

#: The git libraries `gitops` must never import, spelled for that module's own rule.
GIT_LIBRARIES: frozenset[str] = frozenset({"git", "GitPython", "dulwich", "pygit2"})


def _dotted(node: ast.expr, aliases: Mapping[str, str]) -> str | None:
    """The dotted name an expression spells, with import aliases resolved.

    `sp.run` becomes `subprocess.run` after `import subprocess as sp`: an alias hides
    a capability, it does not remove one.
    """

    parts: list[str] = []
    current: ast.expr = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    parts.append(aliases.get(current.id, current.id))
    return ".".join(reversed(parts))


def _refusal(dotted: str) -> bool:
    """True when a dotted name is a process or a repository."""

    return (
        dotted.partition(".")[0] in FORBIDDEN_MODULES
        or dotted in FORBIDDEN_ATTRS
        or dotted.rpartition(".")[2] in FORBIDDEN_NAMES
    )


def _import_refusal(dotted: str) -> bool:
    """True when an *import* of this dotted name would reach a capability.

    Stricter than `_refusal`, and only for imports: a `from`/`import` statement cannot
    name a settings key, so a forbidden word anywhere in its path is a dependency
    (`import asyncio.subprocess` names the capability in a component, not at the root).
    In an expression the root is what counts, because `settings.git.branch_prefix` is a
    branch-prefix setting and not a library — `core/config.py` really does carry it.
    """

    return _refusal(dotted) or any(part in FORBIDDEN_MODULES for part in dotted.split("."))


def _literal(node: ast.expr | None) -> str | None:
    """A call argument written as a string literal; None when it is computed.

    This is the guard's honest limit, stated rather than hidden: `importlib.import_module(name)`
    with `name` read from the environment (`core/limits.py` does exactly that for the
    tokenizer) cannot be resolved by reading the file, and the guard does not pretend
    otherwise. What it does refuse is a literal spelling in a dynamic load.
    """

    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _aliases(tree: ast.AST) -> dict[str, str]:
    """Local name -> real dotted name, for `import x as y` and `from m import n as k`."""

    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bound[alias.asname] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            for alias in node.names:
                if alias.asname:
                    bound[alias.asname] = f"{node.module}.{alias.name}"
    return bound


def _scan(tree: ast.Module, origin: str = "") -> list[tuple[int, str]]:
    """Every `(line, capability)` the module reaches; `origin` names the enclosing call."""

    aliases = _aliases(tree)
    found: list[tuple[int, str]] = []

    def report(node: ast.expr | ast.stmt, what: str) -> None:
        found.append((node.lineno, f"{origin}{what}"))

    # Only the outermost node of an `a.b.c` chain reports: the inner parts are pieces
    # of the same dotted name, and counting them twice would read as two violations.
    inner = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Attribute)}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _import_refusal(alias.name):
                    report(node, f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            members = ", ".join(alias.name for alias in node.names)
            if node.level == 0 and node.module:
                if _import_refusal(node.module):
                    report(node, f"from {node.module} import {members}")
                for alias in node.names:
                    dotted = f"{node.module}.{alias.name}"
                    if _import_refusal(dotted):
                        report(node, f"{dotted} via from {node.module} import {alias.name}")
            else:
                # A relative import names this package's own path, which is not a
                # library. Only a member whose name is a capability on its own bites.
                for alias in node.names:
                    if alias.name in FORBIDDEN_NAMES:
                        spelled = "." * node.level + (node.module or "")
                        report(node, f"from {spelled} import {alias.name}")
        elif isinstance(node, ast.Name | ast.Attribute):
            if id(node) in inner:
                continue
            if not isinstance(node.ctx, ast.Load):
                # A binding is not a reach: `core/config.py` has a settings field
                # named `git`, and naming a key is not naming a library.
                continue
            dotted = _dotted(node, aliases)
            if dotted is not None and _refusal(dotted):
                report(node, dotted)
        elif isinstance(node, ast.Call):
            func = _dotted(node.func, aliases)
            literal = _literal(node.args[0] if node.args else None)
            if func in _LOADERS and literal is not None:
                # A literal module name in a dynamic load is an import spelled as a
                # string, so it takes the import rule rather than the expression rule:
                # loading a module named "asyncio.subprocess" reaches the same
                # capability as importing it, and a root-only reading would miss it.
                if _import_refusal(literal):
                    report(node, f'{func}("{literal}")')
            elif func in _ATTR_REACH and len(node.args) >= 2:
                attr = _literal(node.args[1])
                if attr is not None:
                    holder = node.args[0]
                    base = (
                        _dotted(holder, aliases)
                        if isinstance(holder, ast.Name | ast.Attribute)
                        else None
                    )
                    target = f"{base}.{attr}" if base else attr
                    if _refusal(target):
                        report(node, f'{target} reached by {func}("{attr}")')
            elif func in _COMPILED and literal is not None:
                # A string this module runs as code is code. A string that does not
                # parse cannot be run either, so there is nothing to report.
                try:
                    compiled = ast.parse(literal)
                except SyntaxError:
                    continue
                label = f'{func}("{literal}") -> '
                for _lineno, what in _scan(compiled, label):
                    found.append((node.lineno, what))
    return found


def guard_findings(root: Path = PACKAGE) -> list[str]:
    """Every process or repository the package under `root` can reach, as `path:line what`.

    Empty means clean. The scan root is a parameter so a test can point this same
    guard at a fixture tree instead of the shipped one; the shipped package is the
    default because it is the only subject of the contract.

    A module that does not parse is not skipped: `ast.parse` raises and the build
    fails. A guard that shrugs at a file it could not read would be a hole.
    """

    findings: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        name = path.relative_to(root).as_posix()
        findings += [f"{name}:{lineno} {what}" for lineno, what in _scan(tree)]
    return findings


def imported_names(root: Path) -> list[str]:
    """Absolute module names the modules under `root` import.

    Relative imports are this repository's own paths, so they are not evidence that a
    module reached for a third-party library.
    """

    names: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names += [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names.append(node.module)
    return names


def plant(root: Path, name: str, body: str) -> Path:
    """A module on disk under `root`, exactly as a real card would have left it."""

    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def test_the_shipped_package_reaches_no_process() -> None:
    """The contract, on the tree that ships: no capability, read structurally.

    The package carries honest prose about what it does not do (`gitops`, `tools/`,
    `core/config.py`'s `git` settings group) and it stays worded as it is: none of it
    is evidence, and none of it was reworded to satisfy this test.
    """

    assert guard_findings() == []


def test_prose_naming_a_forbidden_word_is_not_evidence(tmp_path: Path) -> None:
    """An honest docstring or comment passes (KBN-24's whole reason for existing)."""

    plant(
        tmp_path,
        "quiet.py",
        '"""A reader that starts no process of its own.\n\n'
        "It never calls subprocess, never runs git, and never reaches for Popen,\n"
        'os.system or shutil.which: the fact it reports was typed by an actor.\n"""\n\n'
        "# The old guard read this comment as a violation: the words are not.\n"
        "# subprocess.run(['git', 'status']) is not in this module.\n"
        "def summary() -> str:\n"
        '    """No subprocess here, and the word "dulwich" in a docstring."""\n\n'
        '    return "runs no git, starts no subprocess"\n',
    )
    assert guard_findings(tmp_path) == []


def test_a_setting_named_git_is_not_a_capability(tmp_path: Path) -> None:
    """A binding that spells the word is not a reach.

    `core/config.py` really does carry `git: Git = Git()` — the branch-prefix and
    default-branch settings — and a guard that reported that field would be a guard a
    developer has to work around, which is the defect this card removes.
    """

    plant(
        tmp_path,
        "config.py",
        "class Git:\n"
        "    branch_prefix = 'kaban'\n\n\n"
        "class Settings:\n"
        "    git: Git = Git()\n\n\n"
        "settings = Settings()\n"
        "prefix = settings.git.branch_prefix\n",
    )
    assert guard_findings(tmp_path) == []


def test_a_module_that_really_imports_it_is_reported(tmp_path: Path) -> None:
    """The other half of the proof: a real import is reported, with its file and line."""

    path = plant(tmp_path, "loud.py", "import subprocess\n\nsubprocess.run(['git', 'status'])\n")
    findings = guard_findings(tmp_path)
    assert findings == [
        "loud.py:1 import subprocess",
        "loud.py:3 subprocess.run",
    ], findings
    assert path.read_text(encoding="utf-8").startswith("import subprocess")


#: Every capability the old text scan refused, spelled the ways a module can reach it.
#: Each row must still be reported, or this card has weakened the guard.
CAPABILITIES: tuple[tuple[str, str, str], ...] = (
    # --- imports of a module that executes, or that opens a repository ------------
    ("import subprocess", "import subprocess\n", "subprocess"),
    ("from subprocess import run", "from subprocess import run\n", "subprocess"),
    (
        "import subprocess as sp",
        "import subprocess as sp\n\nsp.run(['ls'])\n",
        "subprocess",
    ),
    (
        "from subprocess import Popen",
        "from subprocess import Popen\n\nPopen(['ls'])\n",
        "Popen",
    ),
    ("import pygit2", "import pygit2\n", "pygit2"),
    ("import dulwich.repo", "import dulwich.repo\n", "dulwich"),
    (
        "import asyncio.subprocess",
        "import asyncio.subprocess\n\nasyncio.subprocess.run(['ls'])\n",
        "subprocess",
    ),
    ("import git", 'import git\n\nrepo = git.Repo(".")\n', "git"),
    (
        "import git as gpl",
        'import git as gpl\n\nrepo = gpl.Repo(".")\n',
        "git",
    ),
    ("import pty", "import pty\n\npty.spawn('/bin/sh')\n", "pty"),
    ("from pty import spawn", "from pty import spawn\n\nspawn('/bin/sh')\n", "pty"),
    # --- capabilities reached through a module the server does use ------------------
    ('os.system', "import os\n\nos.system('ls')\n", "os.system"),
    ("os.fork", "import os\n\nos.fork()\n", "os.fork"),
    ("from os import fork", "from os import fork\n\nfork()\n", "os.fork"),
    ("from os import system", "from os import system\n\nsystem('ls')\n", "os.system"),
    ('shutil.which', "import shutil\n\nshutil.which('git')\n", "shutil.which"),
    (
        "asyncio.create_subprocess_exec",
        "import asyncio\n\nasyncio.create_subprocess_exec('ls')\n",
        "asyncio.create_subprocess",
    ),
    (
        "asyncio.create_subprocess_shell",
        "import asyncio\n\nasyncio.create_subprocess_shell('ls')\n",
        "asyncio.create_subprocess",
    ),
    (
        "subprocess.run reached by an ordinary import",
        "import subprocess\n\nsubprocess.run(['ls'])\n",
        "subprocess.run",
    ),
    # --- the rest of the os process-starting surface (KBN-28) -----------------------
    ("os.popen", "import os\n\nos.popen('ls')\n", "os.popen"),
    ("os.forkpty", "import os\n\nos.forkpty()\n", "os.forkpty"),
    ("os.startfile", "import os\n\nos.startfile('report.pdf')\n", "os.startfile"),
    ("os.execl", "import os\n\nos.execl('/bin/ls', 'ls')\n", "os.execl"),
    ("os.execle", "import os\n\nos.execle('/bin/ls', 'ls', {})\n", "os.execle"),
    ("os.execlp", "import os\n\nos.execlp('ls', 'ls')\n", "os.execlp"),
    ("os.execlpe", "import os\n\nos.execlpe('ls', 'ls', {})\n", "os.execlpe"),
    ("os.execv", "import os\n\nos.execv('/bin/ls', ['ls'])\n", "os.execv"),
    ("os.execve", "import os\n\nos.execve('/bin/ls', ['ls'], {})\n", "os.execve"),
    ("os.execvp", "import os\n\nos.execvp('ls', ['ls'])\n", "os.execvp"),
    ("os.execvpe", "import os\n\nos.execvpe('ls', ['ls'], {})\n", "os.execvpe"),
    (
        "os.posix_spawn",
        "import os\n\nos.posix_spawn('/bin/ls', ['ls'], {})\n",
        "os.posix_spawn",
    ),
    (
        "os.posix_spawnp",
        "import os\n\nos.posix_spawnp('ls', ['ls'], {})\n",
        "os.posix_spawnp",
    ),
    ("os.spawnl", "import os\n\nos.spawnl(os.P_NOWAIT, '/bin/ls', 'ls')\n", "os.spawnl"),
    (
        "os.spawnle",
        "import os\n\nos.spawnle(os.P_NOWAIT, '/bin/ls', 'ls', {})\n",
        "os.spawnle",
    ),
    ("os.spawnlp", "import os\n\nos.spawnlp(os.P_NOWAIT, 'ls', 'ls')\n", "os.spawnlp"),
    (
        "os.spawnlpe",
        "import os\n\nos.spawnlpe(os.P_NOWAIT, 'ls', 'ls', {})\n",
        "os.spawnlpe",
    ),
    (
        "os.spawnv",
        "import os\n\nos.spawnv(os.P_NOWAIT, '/bin/ls', ['ls'])\n",
        "os.spawnv",
    ),
    (
        "os.spawnve",
        "import os\n\nos.spawnve(os.P_NOWAIT, '/bin/ls', ['ls'], {})\n",
        "os.spawnve",
    ),
    ("os.spawnvp", "import os\n\nos.spawnvp(os.P_NOWAIT, 'ls', ['ls'])\n", "os.spawnvp"),
    (
        "os.spawnvpe",
        "import os\n\nos.spawnvpe(os.P_NOWAIT, 'ls', ['ls'], {})\n",
        "os.spawnvpe",
    ),
    # --- dynamic loading: an import-only AST walk would miss these ------------------
    ('__import__("subprocess")', '__import__("subprocess").run(["ls"])\n', "subprocess"),
    ('__import__("pygit2")', '__import__("pygit2")\n', "pygit2"),
    (
        'builtins.__import__("subprocess")',
        'import builtins\n\nbuiltins.__import__("subprocess").run(["ls"])\n',
        "subprocess",
    ),
    (
        '__builtins__.__import__("pygit2")',
        '__builtins__.__import__("pygit2")\n',
        "pygit2",
    ),
    (
        "importlib.import_module",
        'import importlib\n\nimportlib.import_module("subprocess")\n',
        "subprocess",
    ),
    (
        "import_module from importlib",
        'from importlib import import_module\n\nimport_module("pygit2")\n',
        "pygit2",
    ),
    (
        "import_module of a capability in a component",
        'import importlib\n\nimportlib.import_module("asyncio.subprocess")\n',
        "subprocess",
    ),
    (
        'getattr(os, "system")',
        'import os\n\ngetattr(os, "system")("ls")\n',
        "os.system",
    ),
    # --- a string the module runs as code is code, not prose ------------------------
    ('exec("import subprocess")', 'exec("import subprocess")\n', "subprocess"),
    ('compile("import git", ...)', 'compile("import git", "<string>", "exec")\n', "git"),
)


@pytest.mark.parametrize(
    ("label", "source", "capability"),
    CAPABILITIES,
    ids=[row[0] for row in CAPABILITIES],
)
def test_every_capability_the_guard_was_written_for_still_bites(
    label: str, source: str, capability: str, tmp_path: Path
) -> None:
    """Nothing the ten tokens refused is now legal (KBN-24 acceptance 3)."""

    plant(tmp_path, "probe.py", source)
    findings = guard_findings(tmp_path)
    assert findings, f"{label}: the guard stopped seeing a capability it used to refuse"
    assert any(capability in hit for hit in findings), (label, findings)


def test_an_unparseable_module_is_reported_not_skipped(tmp_path: Path) -> None:
    """A file the guard cannot read fails the build instead of passing it."""

    plant(tmp_path, "broken.py", "def run(:\n    pass\n")
    with pytest.raises(SyntaxError):
        guard_findings(tmp_path)


def test_the_gitops_module_names_no_git_library() -> None:
    """`gitops` records reports; it does not talk to a repository at all.

    The same intent as before, read from the import list rather than from lines of
    text: this repository's own paths (`from .repo import branch_rows`) are not
    libraries, and only an import of one would be.
    """

    statements = imported_names(PACKAGE / "modules" / "gitops")
    offenders = [name for name in statements if name.partition(".")[0] in GIT_LIBRARIES]
    assert offenders == [], f"gitops imports a git library: {offenders}"


def test_the_gitops_rule_ignores_prose_and_reads_imports(tmp_path: Path) -> None:
    """The gitops rule, proven both ways on a fixture shaped like the real module."""

    plant(
        tmp_path,
        "modules/gitops/service.py",
        '"""The branch ledger. It records reports and never runs git.\n\n'
        "Nothing here imports GitPython, dulwich or pygit2; the server holds no\n"
        "repository, so a repository fact can only be typed by an actor.\n\"\"\"\n\n"
        "from .repo import branch_rows\n",
    )
    assert imported_names(tmp_path / "modules" / "gitops") == [], "gitops prose read as an import"

    plant(
        tmp_path,
        "modules/gitops/repo.py",
        '"""Rows for card_branches."""\n\nimport git\n\nrepo = git.Repo(".")\n',
    )
    offenders = [
        name
        for name in imported_names(tmp_path / "modules" / "gitops")
        if name.partition(".")[0] in GIT_LIBRARIES
    ]
    assert offenders == ["git"], offenders
