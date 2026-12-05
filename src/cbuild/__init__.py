from typing import Callable
from pathlib import Path
from packaging.specifiers import SpecifierSet
from functools import wraps
from typing import Any
import asyncio
from collections.abc import Coroutine, Awaitable
import copy
from wcmatch import glob
from . import av_compilers

repos = set()

def cli_main() -> None:
    current_dir = Path.cwd()

def set_repositories(*_repos: str):
    global repos
    repos = set()
    for repo in _repos:
        repos.add(repo)

class _BuildStep:
    def __init__(self, name: str, fileTargets: list[str], buildDependencies: list[str], fn: Callable[..., Coroutine]):
        self.name = name
        self.ft = fileTargets
        self.bd = buildDependencies
        self.fn = fn

    def __hash__(self):
        return hash((self.name, self.ft, self.bd))

    def __call__(self, *args: Any, **kwds: Any) -> Coroutine:
        return self.fn(*args, **kwds)

    def __deepcopy__(self):
        return _BuildStep(self.name, copy.deepcopy(self.ft), copy.deepcopy(self.bd), copy.deepcopy(self.fn))

    def steps(self) -> int:
        return sum(
            map(
                lambda x: len(glob.glob(
                    x,
                    flags=glob.GLOBSTAR | glob.BRACE
                )),
                self.ft
            )
        )

class Application:
    def __init__(self, name: str):
        self.name = name
        self.requirements = []
        self.build_steps = {}
        self.build_progress: dict[_BuildStep, list[Coroutine]]

    def dependency(self, *packages: tuple[str, SpecifierSet | None] | str):
        self.requirements.extend(packages)

    def step(self, fn: Callable) -> _BuildStep:
        b = _BuildStep(fn.__qualname__, [], [], fn)
        return b

    def require(self, *steps: _BuildStep) -> Callable[[_BuildStep], _BuildStep]:
        def decorator(fn: _BuildStep):
            fn2 = copy.deepcopy(fn)
            fn2.bd.extend(map(lambda x: x.name, steps))
            return fn2
        return decorator

    def forEach(self, *globs: str) -> Callable[[_BuildStep], _BuildStep]:
        def decorator(fn: _BuildStep):
            nb = copy.deepcopy(fn)
            @wraps(fn.fn)
            async def fn2():
                for globPattern in globs:
                    files = glob.glob(
                        globPattern,
                        flags=glob.GLOBSTAR | glob.BRACE
                    )
                    for file in files:
                        path = Path(file)
                        promise: Coroutine = fn(path)
                        progress = (self.build_progress.get(nb) or [])
                        progress.append(promise)
                        self.build_progress[nb] = progress

            nb.fn = fn2
            nb.ft.extend(globs)
            return nb

        return decorator

async def compile_c(file: Path):
    if av_compilers.has_clang():
        await asyncio.create_subprocess_exec(
            "clang", "-c", file.absolute(), "-o", Path.cwd() / "build" / (file.name.removesuffix(".c") + ".o")
        )
    elif av_compilers.has_gcc():
        await asyncio.create_subprocess_exec(
            "gcc", "-c", file.absolute(), "-o", Path.cwd() / "build" / (file.name.removesuffix(".c") + ".o")
        )
    elif av_compilers.has_msvc():
        await asyncio.create_subprocess_exec(
            "cl", "/c", "/TC", file.absolute(), "/Fo" + str((Path.cwd() / "build" / (file.name.removesuffix(".c") + ".o")).relative_to(Path.cwd()))
        )
    else:
        raise RuntimeError()

async def compile_cpp(file: Path):
    if av_compilers.has_clang():
        await asyncio.create_subprocess_exec(
            "clang++", "-c", file.absolute(), "-o", Path.cwd() / "build" / (file.name.removesuffix(".c") + ".o")
        )
    elif av_compilers.has_gcc():
        await asyncio.create_subprocess_exec(
            "g++", "-c", file.absolute(), "-o", Path.cwd() / "build" / (file.name.removesuffix(".cpp").removesuffix(".cxx") + ".o")
        )
    elif av_compilers.has_msvc():
        await asyncio.create_subprocess_exec(
            "cl", "/c", "/TP", file.absolute(), "/Fo" + str((Path.cwd() / "build" / (file.name.removesuffix(".c") + ".o")).relative_to(Path.cwd()))
        )
    else:
        raise RuntimeError()

async def compile_auto(file: Path):
    name = file.name.lower()
    if name.endswith(".cpp") or name.endswith("cxx"):
        await compile_cpp(file)
    elif name.endswith(".c"):
        await compile_c(file)
    else:
        raise RuntimeError()
