import subprocess

def check_compiler(*args: str) -> bool:
    try:
        subprocess.run(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False
        )
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False


def has_clang() -> bool:
    return check_compiler("clang", "--version")

def has_clang_cpp() -> bool:
    return check_compiler("clang++", "--version")

def has_gcc() -> bool:
    return check_compiler("gcc", "--version")

def has_gpp() -> bool:
    return check_compiler("g++", "--version")

def has_msvc() -> bool:
    return check_compiler("cl.exe", "/?")
