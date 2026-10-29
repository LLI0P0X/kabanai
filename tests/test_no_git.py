"""The shipped server runs no git, no subprocess and no model (task.md §1).

Branch state arrives only as a report the actor typed, and lands in `card_branches`
(docs/07, docs/09-external-work-services). Probing a repository for truth would be a
defect, so the
rule is enforced twice: pyproject keeps the ruff `S` family out of the lint set with
a comment saying why, and this test reads the shipped package to prove the claim.
"""

from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "backend" / "kabanai"

#: Names whose only sane use in this package would be to execute something.
FORBIDDEN = (
    "subprocess",
    "GitPython",
    "dulwich",
    "pygit2",
    "os.system",
    "Popen",
    "shutil.which",
    "pty.",
    "asyncio.create_subprocess",
    "os.fork",
)


def shipped_lines() -> list[tuple[str, int, str]]:
    """Every line of the shipped package, with its file and number."""

    found: list[tuple[str, int, str]] = []
    for path in sorted(PACKAGE.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            found.append((str(path.relative_to(PACKAGE)), number, line))
    return found


def test_nothing_in_the_package_executes_a_process() -> None:
    hits = [
        f"{name}:{number}"
        for name, number, line in shipped_lines()
        for word in FORBIDDEN
        if word in line
    ]
    assert hits == [], f"the server learned to run a process: {hits}"


def test_the_gitops_module_names_no_git_library() -> None:
    """`gitops` records reports; it does not talk to a repository at all."""

    imports = [
        line.strip()
        for name, _number, line in shipped_lines()
        if name.startswith("modules/gitops") and line.lstrip().startswith(("import ", "from "))
    ]
    assert all("git" not in statement.partition("import")[2] for statement in imports), (
        f"gitops imports a git library: {imports}"
    )
