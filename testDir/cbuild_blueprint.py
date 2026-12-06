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
@app.forAll("**/*.o")
@app.step
async def link_main(objectFiles: list[Path]):
    await link(
        objectFiles,
        Path("main")
    )
