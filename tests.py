"""Build and run the PaulTalk test suite. See test_modules/suite/README.md."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOOLS = ROOT / "executables"
SUFFIX = ".exe" if os.name == "nt" else ""
COMPILER = TOOLS / f"paultalk{SUFFIX}"


def main(arguments: list[str]) -> int:
    # Always build the runner with the installed compiler. --compiler selects
    # the compiler exercised by the tests, which may itself be broken.
    env = dict(os.environ, PTALK_HOME=str(ROOT), PTALK_TEST_PYTHON=sys.executable)
    env["PATH"] = str(TOOLS) + os.pathsep + env["PATH"]
    parent = Path(env.get("PTALK_TEST_BIN_DIR", ROOT / "temp_bin")).resolve()
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="tests-", dir=parent) as directory:
        runner = Path(directory) / f"suite{SUFFIX}"
        command = [COMPILER, "compile", "test_modules/suite/main.mini", "--debug", "--build-dir", "temp_build"]
        status = subprocess.run([*command, "-o", runner], cwd=ROOT, env=env)
        if status.returncode:
            return status.returncode
        return subprocess.call([runner, *arguments], cwd=ROOT, env=env)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
