import asyncio
from pathlib import Path
from cbuild import (
    compile_c,
    compile_cpp,
    link,
    BuildTarget
)

app = BuildTarget("testProgram")


@app.forEach("*.c")
@app.step
async def build_c(file: Path):
    await compile_c(file)


@app.forEach("*.cpp")
@app.step
async def build_cpp(file: Path):
    await compile_cpp(file)

@app.require(build_c, build_cpp)
@app.step
async def link_main():
    await link(
        [
            Path("c1.o"),
            Path("c2.o"),
            Path("c3.o"),
            Path("cpp1.o"),
            Path("cpp2.o"),
            Path("cpp3.o"),
            Path("cpp4.o"),
            Path("main.o")
        ],
        Path("main")
    )


asyncio.run(app.build())