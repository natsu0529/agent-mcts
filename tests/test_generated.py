"""Generated-tests value: reply parsing, the derived command, and scoring attempts on
suites a fake writer returns. The suites really run under pytest; no API calls."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from agent_mcts.adapters.base import AdapterError, EpisodeResult, TokenUsage
from agent_mcts.core import generated
from agent_mcts.core.generated import (
    GeneratedSuite,
    GeneratedTestsValueFunction,
    SuiteWriter,
    default_command,
    parse_suite,
)
from agent_mcts.core.value import Evaluation
from agent_mcts.project import ValueConfig

COMMAND = f"{sys.executable} -m pytest -q -p no:cacheprovider {{file}}"

SUITE = """\
from calc import add

def test_small():
    assert add(1, 2) == 3

def test_negative():
    assert add(-1, -1) == -2

def test_zero():
    assert add(0, 0) == 0

def test_large():
    assert add(10**6, 1) == 1000001
"""


def reply(path: str = "tests/test_calc_more.py", body: str = SUITE) -> str:
    return f"<TestFile>{path}</TestFile>\n```python\n{body}```\n"


class FakeWriter:
    """Returns scripted replies; an Exception in the script is raised instead."""

    def __init__(self, replies: list[str | Exception], *, cost_usd: float | None = 0.1) -> None:
        self.replies = list(replies)
        self.cost_usd = cost_usd
        self.calls: list[dict[str, Any]] = []

    @property
    def name(self) -> str:
        return "fake-writer"

    @property
    def reports_cost(self) -> bool:
        return self.cost_usd is not None

    async def run_episode(
        self, prompt: str, workdir: Path, *, resume_session: str | None = None
    ) -> EpisodeResult:
        self.calls.append(
            {
                "prompt": prompt,
                "files": sorted(str(p.relative_to(workdir)) for p in workdir.rglob("*.py")),
            }
        )
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return EpisodeResult(
            session_id=f"w{len(self.calls)}",
            summary=item,
            cost_usd=self.cost_usd,
            usage=TokenUsage(input_tokens=100, output_tokens=10),
        )


class FixedTests:
    def __init__(self, score: float, detail: str = "3 passed") -> None:
        self.score = score
        self.detail = detail

    async def evaluate(self, workdir: Path) -> Evaluation:
        return Evaluation(score=self.score, detail=self.detail)


@pytest.fixture(autouse=True)
def _write_bytecode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the suites the way CI does: pytest leaves __pycache__ next to them."""
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)


@pytest.fixture
def calc_repo(repo: Path) -> tuple[Path, str]:
    """The base commit: a stub to implement and one visible test."""
    (repo / "calc.py").write_text("def add(a, b):\n    raise NotImplementedError\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "conftest.py").write_text(
        "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parent.parent))\n"
    )
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "stub"], cwd=repo, check=True)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()
    return repo, head


def attempt(tmp_path: Path, name: str, body: str) -> Path:
    """A worktree-like directory holding one attempt at calc.py."""
    work = tmp_path / name
    (work / "tests").mkdir(parents=True)
    (work / "tests" / "conftest.py").write_text(
        "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parent.parent))\n"
    )
    (work / "calc.py").write_text(body)
    return work


def value_fn(
    calc_repo: tuple[Path, str], writer: FakeWriter, store: Path, **kwargs: Any
) -> GeneratedTestsValueFunction:
    repo, head = calc_repo
    return GeneratedTestsValueFunction(
        FixedTests(1.0),
        SuiteWriter(writer, task="implement add", repo=repo, base_commit=head),
        store=store,
        command=COMMAND,
        **kwargs,
    )


# -- parsing and the derived command ------------------------------------------------


def test_parse_suite_keeps_the_directory_and_uses_its_own_name() -> None:
    suite = parse_suite(reply("pkg/tests/test_thing.py"), index=2)
    assert suite is not None
    assert suite.path == "pkg/tests/test_agent_mcts_generated_2.py"
    assert suite.content == SUITE


@pytest.mark.parametrize("path", ["/etc/test_x.py", "../outside/test_x.py"])
def test_parse_suite_refuses_paths_outside_the_repo(path: str) -> None:
    suite = parse_suite(reply(path), index=1)
    assert suite is not None
    assert suite.path == "tests/test_agent_mcts_generated_1.py"


def test_parse_suite_without_a_code_block_is_none() -> None:
    assert parse_suite("<TestFile>tests/test_x.py</TestFile> no code here", index=1) is None


def test_parse_suite_keeps_backticks_inside_the_code() -> None:
    # A test of Markdown code spans: the ``` inside the string must not end the block.
    body = 'def test_fence():\n    assert render("```a```") == "<code>a</code>"\n'
    suite = parse_suite(reply(body=body), index=1)
    assert suite is not None
    assert suite.content == body


def test_parse_suite_closes_on_a_fence_at_least_as_long() -> None:
    body = "x = 1\n```\ny = 2\n"
    text = f"<TestFile>tests/test_x.py</TestFile>\n````python\n{body}````\nthe end\n"
    suite = parse_suite(text, index=1)
    assert suite is not None
    assert suite.content == body


def test_parse_suite_ignores_text_after_the_block() -> None:
    text = reply() + "Notes:\n```\nnot the file\n```\n"
    suite = parse_suite(text, index=1)
    assert suite is not None
    assert suite.content == SUITE


@pytest.mark.parametrize(
    ("value_command", "expected"),
    [
        ("python -m pytest -q tests", "python -m pytest -q -p no:cacheprovider {file}"),
        ("uv run pytest", "uv run pytest -q -p no:cacheprovider {file}"),
        (
            "uv run --with pytest pytest -q",
            "uv run --with pytest pytest -q -p no:cacheprovider {file}",
        ),
        (
            "uvx --from pytest pytest tests",
            "uvx --from pytest pytest -q -p no:cacheprovider {file}",
        ),
        ("/x/.venv/bin/pytest -x", "/x/.venv/bin/pytest -q -p no:cacheprovider {file}"),
        ("npm test", None),
        ("make test", None),
    ],
)
def test_default_command(value_command: str, expected: str | None) -> None:
    assert default_command(value_command) == expected


def test_config_rejects_judge_and_generated_tests_together() -> None:
    with pytest.raises(ValidationError, match="choose one"):
        ValueConfig(judge=True, generate_tests=True)


def test_config_requires_the_file_placeholder() -> None:
    with pytest.raises(ValidationError, match="must contain"):
        ValueConfig(generate_tests=True, generate_command="pytest -q")


# -- scoring ------------------------------------------------------------------------


def test_attempts_are_scored_on_the_generated_suites(
    calc_repo: tuple[Path, str], tmp_path: Path
) -> None:
    writer = FakeWriter([reply(), reply()])
    fn = value_fn(calc_repo, writer, tmp_path / "store", suites=2)

    right = attempt(tmp_path, "right", "def add(a, b):\n    return a + b\n")
    first = asyncio.run(fn.evaluate(right))
    # Tests 1.0 and every generated test passes.
    assert first.score == pytest.approx(1.0)
    assert first.test_score == 1.0
    assert first.generated_score == pytest.approx(1.0)
    assert "all passed" in first.detail
    # The evaluation that wrote the suites carries their cost.
    assert first.cost_usd == pytest.approx(0.2)
    assert first.usage == TokenUsage(input_tokens=200, output_tokens=20)

    # The writer saw the base commit, not an attempt.
    assert "calc.py" in writer.calls[0]["files"]
    assert "implement add" in writer.calls[0]["prompt"]

    wrong = attempt(tmp_path, "wrong", "def add(a, b):\n    return a + b if a >= 0 else 0\n")
    second = asyncio.run(fn.evaluate(wrong))
    # test_negative fails in both suites: 3 of 4 pass.
    assert second.generated_score == pytest.approx(0.75)
    assert second.score == pytest.approx(0.5 * 1.0 + 0.5 * 0.75)
    assert "test_negative" in second.detail
    assert second.cost_usd == 0.0  # the suites were already written
    assert len(writer.calls) == 2

    # Nothing is left behind in the attempt, bytecode included.
    for work in (right, wrong):
        assert sorted(p.name for p in (work / "tests").iterdir() if p.suffix == ".py") == [
            "conftest.py"
        ]
        assert not [p for p in work.rglob("*.pyc") if "generated" in p.name]


def test_a_suite_directory_the_attempt_lacks_is_removed_again(
    calc_repo: tuple[Path, str], tmp_path: Path
) -> None:
    fn = value_fn(calc_repo, FakeWriter([reply("checks/deep/test_x.py")]), tmp_path / "s", suites=1)
    work = attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n")
    (work / "checks").mkdir()
    (work / "checks" / "conftest.py").write_text(
        "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parent.parent))\n"
    )

    evaluation = asyncio.run(fn.evaluate(work))

    assert evaluation.generated_score is not None
    # checks/conftest.py is the attempt's own, so its bytecode may stay.
    assert sorted(p.name for p in (work / "checks").iterdir() if p.suffix == ".py") == [
        "conftest.py"
    ]
    assert not (work / "checks" / "deep").exists()
    assert not [p for p in work.rglob("*.pyc") if "generated" in p.name]


def test_suites_are_stored_and_reused_by_a_resumed_search(
    calc_repo: tuple[Path, str], tmp_path: Path
) -> None:
    store = tmp_path / "store"
    asyncio.run(
        value_fn(calc_repo, FakeWriter([reply()]), store, suites=1).evaluate(
            attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n")
        )
    )
    saved = json.loads((store / "suites.json").read_text())
    assert [s["path"] for s in saved["suites"]] == ["tests/test_agent_mcts_generated_1.py"]

    resumed_writer = FakeWriter([])
    evaluation = asyncio.run(
        value_fn(calc_repo, resumed_writer, store, suites=1).evaluate(
            attempt(tmp_path, "b", "def add(a, b):\n    return 0\n")
        )
    )

    assert resumed_writer.calls == []
    assert evaluation.generated_score == pytest.approx(0.25)  # only add(0, 0) == 0


@pytest.mark.parametrize("path", ["../x/test_a.py", "/etc/test_a.py", "tests\\test_a.py", ""])
def test_a_suite_path_must_stay_inside_the_repository(path: str) -> None:
    with pytest.raises(ValidationError, match="suite path"):
        GeneratedSuite(path=path, content="x = 1\n")


def test_a_suite_is_not_written_through_a_symlink_out_of_the_attempt(
    calc_repo: tuple[Path, str], tmp_path: Path
) -> None:
    fn = value_fn(calc_repo, FakeWriter([reply("checks/test_x.py")]), tmp_path / "s", suites=1)
    work = attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (work / "checks").symlink_to(outside)

    evaluation = asyncio.run(fn.evaluate(work))

    assert evaluation.generated_score == 0.0
    assert "outside the attempt" in evaluation.detail
    assert list(outside.iterdir()) == []


def test_a_suite_is_not_written_through_a_dangling_symlink(
    calc_repo: tuple[Path, str], tmp_path: Path
) -> None:
    fn = value_fn(calc_repo, FakeWriter([reply("checks/test_x.py")]), tmp_path / "s", suites=1)
    work = attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (work / "checks").mkdir()
    (work / "checks" / "test_agent_mcts_generated_1.py").symlink_to(outside / "planted.py")

    evaluation = asyncio.run(fn.evaluate(work))

    assert evaluation.generated_score == 0.0
    assert "already exists" in evaluation.detail
    assert list(outside.iterdir()) == []
    assert (work / "checks" / "test_agent_mcts_generated_1.py").is_symlink()


def test_cleanup_does_not_follow_a_symlinked_pycache(
    calc_repo: tuple[Path, str], tmp_path: Path
) -> None:
    fn = value_fn(calc_repo, FakeWriter([reply("checks/test_x.py")]), tmp_path / "s", suites=1)
    work = attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    keep = outside / "test_agent_mcts_generated_1.cpython-311.pyc"
    keep.write_bytes(b"not ours")
    (work / "checks").mkdir()
    (work / "checks" / "conftest.py").write_text(
        "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parent.parent))\n"
    )
    (work / "checks" / "__pycache__").symlink_to(outside)
    before = {p.name: p.read_bytes() for p in outside.iterdir()}

    evaluation = asyncio.run(fn.evaluate(work))

    assert evaluation.generated_score == 1.0
    # Nothing deleted out there and nothing written there either, bytecode included.
    assert {p.name: p.read_bytes() for p in outside.iterdir()} == before
    assert not (work / "checks" / "test_agent_mcts_generated_1.py").exists()


def test_suites_run_where_the_platform_lacks_o_nofollow(
    calc_repo: tuple[Path, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    fn = value_fn(calc_repo, FakeWriter([reply()]), tmp_path / "s", suites=1)

    evaluation = asyncio.run(
        fn.evaluate(attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n"))
    )

    assert evaluation.generated_score == 1.0


def test_cleanup_keeps_bytecode_that_was_there_before(
    calc_repo: tuple[Path, str], tmp_path: Path
) -> None:
    fn = value_fn(calc_repo, FakeWriter([reply("checks/test_x.py")]), tmp_path / "s", suites=1)
    work = attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n")
    (work / "checks" / "__pycache__").mkdir(parents=True)
    (work / "checks" / "conftest.py").write_text(
        "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parent.parent))\n"
    )
    stale = work / "checks" / "__pycache__" / "test_agent_mcts_generated_1.stale-0.pyc"
    stale.write_bytes(b"the attempt's own")

    asyncio.run(fn.evaluate(work))

    assert stale.read_bytes() == b"the attempt's own"


def swapping_fn(
    calc_repo: tuple[Path, str], tmp_path: Path, path: str, swap: str
) -> GeneratedTestsValueFunction:
    """Generated tests whose command swaps a directory on the suite's path mid-run."""
    repo, head = calc_repo
    return GeneratedTestsValueFunction(
        FixedTests(1.0),
        SuiteWriter(FakeWriter([reply(path)]), task="implement add", repo=repo, base_commit=head),
        store=tmp_path / "s",
        command=f"{swap} && echo {{file}} '1 passed'",
        suites=1,
    )


@pytest.mark.parametrize("descriptors", [True, False])
def test_cleanup_does_not_follow_a_directory_swapped_during_the_run(
    calc_repo: tuple[Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    descriptors: bool,
) -> None:
    monkeypatch.setattr(
        generated, "DESCRIPTOR_CLEANUP", generated.DESCRIPTOR_CLEANUP and descriptors
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    precious = outside / "test_agent_mcts_generated_1.py"
    precious.write_text("not ours\n")
    work = attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n")
    (work / "checks").mkdir()
    fn = swapping_fn(
        calc_repo, tmp_path, "checks/test_x.py", f"mv checks moved && ln -s {outside} checks"
    )

    asyncio.run(fn.evaluate(work))

    assert precious.read_text() == "not ours\n"
    assert sorted(p.name for p in outside.iterdir()) == [precious.name]
    if generated.DESCRIPTOR_CLEANUP:
        # Removed where it was created, which the run moved.
        assert not (work / "moved" / precious.name).exists()


@pytest.mark.parametrize("descriptors", [True, False])
def test_cleanup_does_not_remove_a_created_directory_swapped_during_the_run(
    calc_repo: tuple[Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    descriptors: bool,
) -> None:
    monkeypatch.setattr(
        generated, "DESCRIPTOR_CLEANUP", generated.DESCRIPTOR_CLEANUP and descriptors
    )
    outside = tmp_path / "outside"
    (outside / "inner").mkdir(parents=True)
    precious = outside / "inner" / "keep.txt"
    precious.write_text("not ours\n")
    work = attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n")
    fn = swapping_fn(
        calc_repo, tmp_path, "deep/inner/test_x.py", f"mv deep moved && ln -s {outside} deep"
    )

    asyncio.run(fn.evaluate(work))

    assert precious.read_text() == "not ours\n"


@pytest.mark.parametrize("descriptors", [True, False])
def test_cleanup_keeps_what_the_tests_wrote_in_a_directory_it_created(
    calc_repo: tuple[Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    descriptors: bool,
) -> None:
    monkeypatch.setattr(
        generated, "DESCRIPTOR_CLEANUP", generated.DESCRIPTOR_CLEANUP and descriptors
    )
    work = attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n")
    fn = swapping_fn(calc_repo, tmp_path, "deep/test_x.py", "echo done > deep/results.txt")

    evaluation = asyncio.run(fn.evaluate(work))

    assert evaluation.generated_score == 1.0
    assert sorted(p.name for p in (work / "deep").iterdir()) == ["results.txt"]


def test_cleanup_removes_the_suite_from_a_directory_the_tests_renamed(
    calc_repo: tuple[Path, str], tmp_path: Path
) -> None:
    if not generated.DESCRIPTOR_CLEANUP:
        pytest.skip("needs directory descriptors")
    work = attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n")
    fn = swapping_fn(calc_repo, tmp_path, "deep/test_x.py", "mv deep renamed")

    asyncio.run(fn.evaluate(work))

    assert list((work / "renamed").iterdir()) == []
    assert not (work / "deep").exists()


@pytest.mark.parametrize("descriptors", [True, False])
def test_cleanup_removes_the_directories_it_created_once_empty(
    calc_repo: tuple[Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    descriptors: bool,
) -> None:
    monkeypatch.setattr(
        generated, "DESCRIPTOR_CLEANUP", generated.DESCRIPTOR_CLEANUP and descriptors
    )
    work = attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n")
    fn = swapping_fn(calc_repo, tmp_path, "deep/er/test_x.py", "true")

    asyncio.run(fn.evaluate(work))

    assert not (work / "deep").exists()


def test_a_new_run_can_reuse_the_suites_an_earlier_run_wrote(
    calc_repo: tuple[Path, str], tmp_path: Path
) -> None:
    earlier = tmp_path / "earlier"
    asyncio.run(
        value_fn(calc_repo, FakeWriter([reply()]), earlier, suites=1).evaluate(
            attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n")
        )
    )

    writer = FakeWriter([])
    store = tmp_path / "later"
    fn = value_fn(calc_repo, writer, store, suites=3, reuse=earlier / "suites.json")
    evaluation = asyncio.run(fn.evaluate(attempt(tmp_path, "b", "def add(a, b):\n    return 0\n")))

    assert writer.calls == []
    assert evaluation.generated_score == pytest.approx(0.25)
    assert evaluation.cost_usd == 0.0
    # The new run keeps its own copy, so a resume does not depend on the original file.
    assert (store / "suites.json").read_text() == (earlier / "suites.json").read_text()


def test_a_failed_writer_leaves_the_tests_alone_in_charge(
    calc_repo: tuple[Path, str], tmp_path: Path
) -> None:
    writer = FakeWriter([AdapterError("boom", cost_known=False), "no code at all"], cost_usd=0.1)
    fn = value_fn(calc_repo, writer, tmp_path / "store", suites=2)

    evaluation = asyncio.run(
        fn.evaluate(attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n"))
    )

    assert evaluation.generated_score is None
    assert evaluation.score == pytest.approx(0.5)  # tests 1.0, generated half scores 0
    assert "Generated tests unavailable" in evaluation.detail
    assert "boom" in evaluation.detail
    assert evaluation.cost_known is False  # the crashed writer's spend is lost


def test_a_suite_that_does_not_compile_is_a_writer_error(
    calc_repo: tuple[Path, str], tmp_path: Path
) -> None:
    broken = 'def test_cut():\n    assert render("\n'
    fn = value_fn(calc_repo, FakeWriter([reply(body=broken)]), tmp_path / "store", suites=1)

    evaluation = asyncio.run(
        fn.evaluate(attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n"))
    )

    assert evaluation.generated_score is None
    assert "does not compile" in evaluation.detail


def test_an_attempt_file_at_the_suite_path_is_not_overwritten(
    calc_repo: tuple[Path, str], tmp_path: Path
) -> None:
    fn = value_fn(calc_repo, FakeWriter([reply()]), tmp_path / "store", suites=1)
    work = attempt(tmp_path, "a", "def add(a, b):\n    return a + b\n")
    own = work / "tests" / "test_agent_mcts_generated_1.py"
    own.write_text("def test_mine():\n    pass\n")

    evaluation = asyncio.run(fn.evaluate(work))

    assert evaluation.generated_score == 0.0
    assert own.read_text() == "def test_mine():\n    pass\n"


def test_missing_test_runner_writes_no_suites(calc_repo: tuple[Path, str], tmp_path: Path) -> None:
    """The run stops at the baseline anyway, so the writer's minutes are not spent."""
    repo, head = calc_repo
    writer = FakeWriter([reply()])

    class MissingRunner:
        async def evaluate(self, workdir: Path) -> Evaluation:
            return Evaluation(score=0.0, detail="", command_missing="not found")

    fn = GeneratedTestsValueFunction(
        MissingRunner(),
        SuiteWriter(writer, task="implement add", repo=repo, base_commit=head),
        store=tmp_path / "suites",
        command=COMMAND,
    )
    result = asyncio.run(fn.evaluate(repo))
    assert result.command_missing == "not found"
    assert writer.calls == []
