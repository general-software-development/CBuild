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
from rich.console import Console
from rich.progress import Progress

repos = set()
global_cons: Console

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
        self.stepsDone = 0

    def __call__(self, *args: Any, **kwds: Any) -> Coroutine:
        return self.fn(*args, **kwds)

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

class BuildTarget:
    def __init__(self, name: str):
        self.name = name
        self.requirements = []
        self.build_steps: dict[str, _BuildStep] = {}
        self.build_progress: dict[_BuildStep, list[asyncio.Task]]

    def dependency(self, *packages: tuple[str, SpecifierSet | None] | str):
        self.requirements.extend(packages)

    def step(self, fn: Callable) -> _BuildStep:
        b = _BuildStep(fn.__qualname__, [], [], fn)
        @wraps(fn)
        def _fn(*args, **kwargs):
            a = fn(*args, **kwargs)
            b.stepsDone += 1
            return a

        b.fn = _fn
        self.build_steps[b.name] = b
        return b

    def require(self, *steps: _BuildStep) -> Callable[[_BuildStep], _BuildStep]:
        def decorator(fn: _BuildStep):
            @wraps(fn.fn)
            async def __inner2(*args, **kwargs):
                for step in steps:
                    for substep in self.build_progress[step]:
                        await substep
                await fn.fn(*args, **kwargs)
            fn2 = copy.deepcopy(fn)
            fn2.bd.extend(map(lambda x: x.name, steps))
            fn2.fn = __inner2
            self.build_steps[fn2.name] = fn2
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
                        async def __inner(path: Path):
                            await fn(path)
                            nb.stepsDone += 1
                        
                        promise: asyncio.Task = asyncio.create_task(__inner(path))
                        progress = (self.build_progress.get(nb) or [])
                        progress.append(promise)
                        self.build_progress[nb] = progress

            nb.fn = fn2
            nb.ft.extend(globs)
            self.build_steps[nb.name] = nb
            return nb

        return decorator

    async def build(self):
        global global_cons
        cons = Console()
        import builtins
        _original_print = builtins.print
        builtins.print = cons.print
        global_cons = cons

        progress = Progress(console = cons)
        progress.start()
        task0 = progress.add_task(f"Building {self.name}", total = sum(map(lambda x: x.steps(), self.build_steps.values())) + len(self.build_steps))

        self.build_progress = {}

        for name, step in self.build_steps.items():
            await step()
            progress.advance(task0)

        tasks = {}

        for bs, steps in self.build_progress.items():
            task = progress.add_task(bs.name, total = len(steps))
            tasks[bs] = task

        await_all = []
        for bs, steps in self.build_progress.items():
            for coroutine in steps:
                async def __inner(bs):
                    await coroutine
                    progress.advance(tasks[bs])
                    progress.advance(task0)
                await_all.append(__inner(bs))

        results = await asyncio.gather(*await_all)
        builtins.print = _original_print
        progress.stop()

async def compile_c(file: Path):
    global global_cons
    (Path.cwd() / "build").mkdir(0o755, True, True)
    if av_compilers.has_clang():
        p = await asyncio.create_subprocess_exec(
            "clang", "-c", file.absolute(), "-o", Path.cwd() / "build" / (file.name.removesuffix(".c") + ".o")
        )
    elif av_compilers.has_gcc():
        p = await asyncio.create_subprocess_exec(
            "gcc", "-c", file.absolute(), "-o", Path.cwd() / "build" / (file.name.removesuffix(".c") + ".o")
        )
    elif av_compilers.has_msvc():
        p = await asyncio.create_subprocess_exec(
            "cl", "/c", "/TC", file.absolute(), "/Fo" + str((Path.cwd() / "build" / (file.name.removesuffix(".c") + ".o")).relative_to(Path.cwd()))
        )
    else:
        raise RuntimeError()

    await p.wait()
    global_cons.print(f"CC\t{file.absolute().relative_to(Path.cwd()).name}")

async def compile_cpp(file: Path):
    global global_cons
    (Path.cwd() / "build").mkdir(0o755, True, True)
    if av_compilers.has_clang():
        p = await asyncio.create_subprocess_exec(
            "clang++", "-c", file.absolute(), "-o", Path.cwd() / "build" / (file.name.removesuffix(".cpp").removesuffix(".cxx") + ".o")
        )
    elif av_compilers.has_gcc():
        p = await asyncio.create_subprocess_exec(
            "g++", "-c", file.absolute(), "-o", Path.cwd() / "build" / (file.name.removesuffix(".cpp").removesuffix(".cxx") + ".o")
        )
    elif av_compilers.has_msvc():
        p = await asyncio.create_subprocess_exec(
            "cl", "/c", "/TP", file.absolute(), "/Fo" + str((Path.cwd() / "build" / (file.name.removesuffix(".cpp").removesuffix(".cxx") + ".o")).relative_to(Path.cwd()))
        )
    else:
        raise RuntimeError()

    await p.wait()
    global_cons.print(f"CXX\t{file.absolute().relative_to(Path.cwd()).name}")

async def compile_auto(file: Path):
    name = file.name.lower()
    if name.endswith(".cpp") or name.endswith("cxx"):
        await compile_cpp(file)
    elif name.endswith(".c"):
        await compile_c(file)
    else:
        raise RuntimeError()

async def link(files: list[Path], output: Path):
    objects = [str((Path.cwd() / "build" / file).absolute()) for file in files]
    destination = Path.cwd() / "build" / output

    destination.parent.mkdir(0o755, parents=True, exist_ok=True)

    if not objects:
        raise ValueError("No object files provided")

    if av_compilers.has_clang_cpp():
        process = await asyncio.create_subprocess_exec(
            "clang++",
            *objects,
            "-o",
            str(destination)
        )

    elif av_compilers.has_gpp():
        process = await asyncio.create_subprocess_exec(
            "g++",
            *objects,
            "-o",
            str(destination)
        )

    elif av_compilers.has_msvc():
        process = await asyncio.create_subprocess_exec(
            "cl.exe",
            "/nologo",
            *objects,
            f"/Fe{destination}"
        )

    else:
        raise RuntimeError("No compatible compiler found")

    if await process.wait() != 0:
        raise RuntimeError(f"Linking failed: {destination}")

    global_cons.print(f"LD\t{destination.absolute().relative_to(Path.cwd()).name}")
