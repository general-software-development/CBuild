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
import argparse
import hashlib
import json
import base64
import os
from enum import IntFlag
from contextvars import ContextVar

class CompileFlags(IntFlag):
    Default = 0b0000
    AllWarnings = 0b0001
    ExtraWarnings = 0b0010
    PedanticWarnings = 0b0100
    ErrorOnAllWarnings = 0b1000

    @classmethod
    def get_gnu(cls, flags: "CompileFlags") -> list[str]:
        result = []

        if flags & cls.PedanticWarnings:
            result.extend(["-Wall", "-Wextra", "-Wpedantic"])
        elif flags & cls.ExtraWarnings:
            result.extend(["-Wall", "-Wextra"])
        elif flags & cls.AllWarnings:
            result.append("-Wall")

        if flags & cls.ErrorOnAllWarnings:
            result.append("-Werror")

        return result

    @classmethod
    def get_msvc(cls, flags: "CompileFlags", *, cpp: bool = True) -> list[str]:
        result = []

        if flags & cls.PedanticWarnings:
            result.append("/W4")

            if cpp:
                result.append("/permissive-")

        elif flags & cls.ExtraWarnings:
            result.append("/W4")

        elif flags & cls.AllWarnings:
            result.append("/W3")

        if flags & cls.ErrorOnAllWarnings:
            result.append("/WX")

        return result

repos = set()
global_cons: Console

_data_dir: Path = Path.cwd() / ".cbuild"

def cli_main() -> None:
    parser = argparse.ArgumentParser("CBuild")
    parser.add_argument("-B", dest="build_dir", default=str(Path.cwd().absolute()), required=False)
    parser.add_argument("-T", "--target", dest="target", default=None, required=False)
    args = parser.parse_args()

    import importlib.util

    build_dir = Path(args.build_dir).resolve()
    recipe_dir = build_dir / "cbuild_blueprint.py"

    global _data_dir
    _data_dir = build_dir / ".cbuild"

    spec = importlib.util.spec_from_file_location(recipe_dir.stem, recipe_dir)
    if spec and spec.loader:
        module = importlib.util.module_from_spec(spec)
    else:
        raise RuntimeError("Failed to load recipe file.")
    spec.loader.exec_module(module)

    for name, value in vars(module).items():
        if isinstance(value, BuildTarget):
            if args.target and value.name == args.target:
                asyncio.run(value.build())
                break
            elif args.target is None:
                asyncio.run(value.build())
                break

def set_repositories(*_repos: str):
    global repos
    repos = set()
    for repo in _repos:
        repos.add(repo)

current_step: ContextVar["_BuildStep | None"] = ContextVar(
    "current_step",
    default=None
)

class _BuildStep:
    def __init__(self, name: str, fileTargets: list[str], buildDependencies: list[str], fn: Callable[..., Coroutine]):
        self.name = name
        self.ft = fileTargets
        self.bd = buildDependencies
        self.fn = fn
        self.stepsDone = 0

        self.cStandard = "c17"
        self.cppStandard = "c++20"
        self.ccppIncludeDirs: list[Path] = []

    async def __call__(self, *args: Any, **kwargs: Any):
        if current_step.get() is not None:
            return await self.fn(*args, **kwargs)

        token = current_step.set(self)

        try:
            return await self.fn(*args, **kwargs)
        finally:
            current_step.reset(token)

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

    def _auto_cache(self, bs: _BuildStep) -> _BuildStep:
        @wraps(bs.fn)
        async def new_fn(*args, **kwargs):
            (_data_dir / ".file-dependency-caches").mkdir(parents=True, exist_ok=True)
            if not (_data_dir / ".file-dependency-caches" / (bs.name + ".json")).exists():
                with open(_data_dir / ".file-dependency-caches" / (bs.name + ".json"), "w") as f:
                    json.dump({}, f)
                
            cache_file = open(_data_dir / ".file-dependency-caches" / (bs.name + ".json"))
            if cache_file.read().strip():
                cache_file.seek(0)
                cache: dict = json.loads(cache_file.read())
            else:
                cache: dict = {}
            cache_file.close()
            
            file_paths: list[Path] = []
            for arg in args:
                if isinstance(arg, Path):
                    file_paths.append(arg)
                elif isinstance(arg, list):
                    for item in arg:
                        if isinstance(item, Path):
                            file_paths.append(item)
            for arg in kwargs.values():
                if isinstance(arg, Path):
                    file_paths.append(arg)
                elif isinstance(arg, list):
                    for item in arg:
                        if isinstance(item, Path):
                            file_paths.append(item)
            file_hashes = {}
            for file_path in file_paths:
                with open(file_path, 'rb') as f:
                    data = f.read()
                    h = hashlib.sha3_512(data, usedforsecurity=True)
                    file_hashes[base64.urlsafe_b64encode(hashlib.sha1(str(file_path.resolve().relative_to(_data_dir.parent.resolve(), walk_up=True)).encode('utf8')).digest()).decode('ascii')] = base64.urlsafe_b64encode(h.digest()).decode('ascii')
            cached_hashes = cache.get("file_hashes", {})
            if file_hashes and all(
                cached_hashes.get(key) == value
                for key, value in file_hashes.items()
            ):
                return
            else:
                r = await bs.fn(*args, **kwargs)
                with open(_data_dir / ".file-dependency-caches" / (bs.name + ".json"), "r") as f:
                    current_cache = json.load(f)
                with open(_data_dir / ".file-dependency-caches" / (bs.name + ".json"), "w") as f:
                    json.dump({
                        "file_hashes": current_cache.get("file_hashes", {}) | file_hashes
                    }, f, indent=4)
                return r

        bs2 = copy.deepcopy(bs)
        bs2.fn = new_fn
        self.build_steps[bs2.name] = bs2
        return bs2

    def step(self, fn: Callable) -> _BuildStep:
        b = _BuildStep(fn.__qualname__, [], [], fn)
        @wraps(fn)
        def _fn(*args, **kwargs):
            a = fn(*args, **kwargs)
            b.stepsDone += 1
            return a

        b.fn = _fn
        b = self._auto_cache(b)
        self.build_steps[b.name] = b
        return b

    def configured_step(self, autoCache: bool = True) -> Callable[[Callable], _BuildStep]:
        def decorator(fn: Callable) -> _BuildStep:
            b = _BuildStep(fn.__qualname__, [], [], fn)
            @wraps(fn)
            def _fn(*args, **kwargs):
                a = fn(*args, **kwargs)
                b.stepsDone += 1
                return a

            b.fn = _fn
            if autoCache:
                b = self._auto_cache(b)
            self.build_steps[b.name] = b
            return b
        return decorator

    def stepConfig(self, cStandard: str = "c17", cppStandard: str = "c++20", includeDirs: list[str | Path] | None = None) -> Callable[[_BuildStep], _BuildStep]:
        def decorator(bs: _BuildStep) -> _BuildStep:
            bs2 = copy.deepcopy(bs)
            bs2.cStandard = cStandard
            bs2.cppStandard = cppStandard

            if includeDirs is not None:
                bs2.ccppIncludeDirs.extend([
                    Path(directory).resolve()
                    for directory in includeDirs
                ])

            self.build_steps[bs2.name] = bs2

            return bs2
        
        return decorator

    def require(self, *steps: _BuildStep) -> Callable[[_BuildStep], _BuildStep]:
        def decorator(fn: _BuildStep):
            @wraps(fn.fn)
            async def __inner2(*args, **kwargs):
                for step in steps:
                    for substep in self.build_progress.get(step, []):
                        await substep
                await fn(*args, **kwargs)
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
            async def fn2(*args, **kwargs):
                for globPattern in globs:
                    files = glob.glob(
                        globPattern,
                        flags=glob.GLOBSTAR | glob.BRACE
                    )
                    for file in files:
                        path = Path(file)
                        async def __inner(path: Path, *args, **kwargs):
                            await fn(path, *args, **kwargs)
                            nb.stepsDone += 1
                        
                        promise: asyncio.Task = asyncio.create_task(__inner(path, *args, **kwargs))
                        progress = (self.build_progress.get(nb) or [])
                        progress.append(promise)
                        self.build_progress[nb] = progress

            nb.fn = fn2
            nb.ft.extend(globs)
            self.build_steps[nb.name] = nb
            return nb

        return decorator

    def forAll(self, *globs: str) -> Callable[[_BuildStep], _BuildStep]:
        def decorator(fn: _BuildStep):
            nb = copy.deepcopy(fn)
            @wraps(fn.fn)
            async def fn2(*args, **kwargs):
                all_files = []
                for globPattern in globs:
                    files = glob.glob(
                        globPattern,
                        flags=glob.GLOBSTAR | glob.BRACE
                    )
                    all_files.extend(map(lambda x: Path(x), files))

                return await fn(all_files, *args, **kwargs)

            nb.fn = fn2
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
                async def __inner(bs, coroutine: asyncio.Task):
                    await coroutine
                    progress.advance(tasks[bs])
                    progress.advance(task0)
                await_all.append(__inner(bs, coroutine))

        results = await asyncio.gather(*await_all)
        builtins.print = _original_print
        progress.stop()

async def compile_c(file: Path, static: bool = False, shared_library: bool = False, position_independent: bool = True, compFlags: CompileFlags = CompileFlags.AllWarnings):
    global global_cons
    (Path.cwd() / "build").mkdir(0o755, True, True)

    gnuflags = (
        ["-fPIC"] if shared_library else
        ["-fPIE"] if position_independent else
        ["-fno-pie", "-fno-pic"]
    )
    gnuflags.extend(CompileFlags.get_gnu(compFlags))

    step = current_step.get()

    standard = step.cStandard if step is not None else "c17"

    gnuflags.append(f"-std={standard}")

    include_dirs = step.ccppIncludeDirs if step is not None else []

    gnu_includes = [
        f"-I{directory}"
        for directory in include_dirs
    ]

    msvc_includes = [
        f"/I{directory}"
        for directory in include_dirs
    ]

    gnuflags.extend(gnu_includes)

    if av_compilers.has_clang():
        p = await asyncio.create_subprocess_exec(
            "clang", "-c", file.absolute(), *gnuflags, "-o", Path.cwd() / "build" / (file.name.removesuffix(".c") + ".o")
        )
    elif av_compilers.has_gcc():
        p = await asyncio.create_subprocess_exec(
            "gcc", "-c", file.absolute(), *gnuflags, "-o", Path.cwd() / "build" / (file.name.removesuffix(".c") + ".o")
        )
    elif av_compilers.has_msvc():
        p = await asyncio.create_subprocess_exec(
            "cl", "/c", "/TC", *CompileFlags.get_msvc(compFlags, cpp=False), f"/std:{standard}", *msvc_includes, "/MT" if static else "/MD", file.absolute(), "/Fo" + str((Path.cwd() / "build" / (file.name.removesuffix(".c") + ".o")).relative_to(Path.cwd()))
        )
    else:
        raise RuntimeError()

    if await p.wait() != 0:
        raise RuntimeError(f"Compilation failed: {file}")
    global_cons.print(f"CC\t{file.absolute().relative_to(Path.cwd()).name}")

async def compile_cpp(file: Path, static: bool = False, shared_library: bool = False, position_independent: bool = True, compFlags: CompileFlags = CompileFlags.AllWarnings):
    global global_cons
    (Path.cwd() / "build").mkdir(0o755, True, True)

    gnuflags = (
        ["-fPIC"] if shared_library else
        ["-fPIE"] if position_independent else
        ["-fno-pie", "-fno-pic"]
    )
    gnuflags.extend(CompileFlags.get_gnu(compFlags))

    step = current_step.get()

    standard = step.cppStandard if step is not None else "c++20"

    gnuflags.append(f"-std={standard}")

    include_dirs = step.ccppIncludeDirs if step is not None else []

    gnu_includes = [
        f"-I{directory}"
        for directory in include_dirs
    ]

    msvc_includes = [
        f"/I{directory}"
        for directory in include_dirs
    ]

    gnuflags.extend(gnu_includes)

    if av_compilers.has_clang():
        p = await asyncio.create_subprocess_exec(
            "clang++", "-c", file.absolute(), *gnuflags, "-o", Path.cwd() / "build" / (file.name.removesuffix(".cpp").removesuffix(".cxx") + ".o")
        )
    elif av_compilers.has_gcc():
        p = await asyncio.create_subprocess_exec(
            "g++", "-c", file.absolute(), *gnuflags, "-o", Path.cwd() / "build" / (file.name.removesuffix(".cpp").removesuffix(".cxx") + ".o")
        )
    elif av_compilers.has_msvc():
        p = await asyncio.create_subprocess_exec(
            "cl", "/c", "/TP", *CompileFlags.get_msvc(compFlags, cpp=True), f"/std:{standard}", "/MT" if static else "/MD", file.absolute(), "/Fo" + str((Path.cwd() / "build" / (file.name.removesuffix(".cpp").removesuffix(".cxx") + ".o")).relative_to(Path.cwd()))
        )
    else:
        raise RuntimeError()

    if await p.wait() != 0:
        raise RuntimeError(f"Compilation failed: {file}")
    global_cons.print(f"CXX\t{file.absolute().relative_to(Path.cwd()).name}")

async def compile_auto(file: Path, static: bool = False, shared_library: bool = False, position_independent: bool = True, compFlags: CompileFlags = CompileFlags.AllWarnings):
    name = file.name.lower()
    if name.endswith(".cpp") or name.endswith("cxx"):
        await compile_cpp(file, static, shared_library, position_independent, compFlags)
    elif name.endswith(".c"):
        await compile_c(file, static, shared_library, position_independent, compFlags)
    else:
        raise RuntimeError()

async def link(files: list[Path], output: Path, *_, static: bool = False, shared_library: bool = False, position_independent: bool = True):
    objects = [str((Path.cwd() / file).absolute()) for file in files]
    destination = Path.cwd() / "build" / output

    destination.parent.mkdir(0o755, parents=True, exist_ok=True)

    if not objects:
        raise ValueError("No object files provided")

    if shared_library and static:
        raise RuntimeError("Tried to build static shared library.")

    if shared_library and not position_independent:
        raise RuntimeError("Tried to build non-PIC shared library.")

    if av_compilers.has_clang_cpp():
        process = await asyncio.create_subprocess_exec(
            "clang++",
            *objects,
            *(['-fpic', '-shared'] if shared_library else ['-static-pie'] if static and position_independent else ['-pie'] if position_independent else ['-no-pie', '-static'] if static else ['-no-pie', ]),
            "-o",
            str(destination)
        )

    elif av_compilers.has_gpp():
        process = await asyncio.create_subprocess_exec(
            "g++",
            *objects,
            *(['-fpic', '-shared'] if shared_library else ['-static-pie'] if static and position_independent else ['-pie'] if position_independent else ['-no-pie', '-static'] if static else ['-no-pie', ]),
            "-o",
            str(destination)
        )

    elif av_compilers.has_msvc():
        process = await asyncio.create_subprocess_exec(
            "cl.exe",
            "/nologo",
            *objects,
            *(["/LD"] if shared_library else []),
            f"/Fe{destination}",
            "/link",
            "/DYNAMICBASE" if position_independent else "/DYNAMICBASE:NO"
        )

    else:
        raise RuntimeError("No compatible compiler found")

    if await process.wait() != 0:
        raise RuntimeError(f"Linking failed: {destination}")

    global_cons.print(f"LD\t{destination.absolute().relative_to(Path.cwd()).name}")
