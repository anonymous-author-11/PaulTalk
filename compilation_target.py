from dataclasses import dataclass
from pathlib import Path
import platform
from typing import ClassVar


WINDOWS_TRIPLE_PARTS = ("windows", "win32", "mingw", "msvc")
LINUX_TRIPLE_PARTS = ("linux",)
DARWIN_TRIPLE_PARTS = ("darwin", "macos")
SUPPORTED_ARCHITECTURES = (
    "aarch64", "aarch64_be", "aarch64e", "loongarch64", "mips64", "mips64el", "powerpc64", "powerpc64le",
    "ppc64", "ppc64le", "riscv64", "s390x", "sparcv9", "systemz", "ve", "x86_64", "x86_64h",
)
THIRTY_TWO_BIT_ARCHITECTURES = (
    "aarch64_32", "arc", "arm", "armeb", "hexagon", "i386", "i486", "i586", "i686", "lanai", "loongarch32",
    "mips", "mipsel", "powerpc", "ppc", "riscv32", "sparc", "sparcel", "thumb", "thumbeb", "x86",
)


@dataclass(frozen=True)
class CompilationTarget:
    triple: str
    source_variants: ClassVar[tuple[str, ...]] = ()
    utility_files: ClassVar[tuple[str, ...]] = ()
    llc_options: ClassVar[tuple[str, ...]] = ()
    object_suffix: ClassVar[str] = ".o"
    object_suffixes: ClassVar[tuple[str, ...]] = (".o", ".obj")

    @classmethod
    def from_triple(cls, triple: str):
        lowered = triple.lower()
        architecture = cls(triple).architecture
        if architecture in THIRTY_TWO_BIT_ARCHITECTURES: raise ValueError(f"32-bit target {triple} is not supported.")
        if architecture not in SUPPORTED_ARCHITECTURES: raise ValueError(f"Target architecture {architecture} is not supported.")
        if any(part in lowered for part in WINDOWS_TRIPLE_PARTS):
            if "msvc" not in lowered: raise ValueError(f"Only the MSVC ABI is supported for Windows target {triple}.")
            return WindowsTarget(triple)
        if any(part in lowered for part in LINUX_TRIPLE_PARTS): return LinuxTarget(triple)
        if any(part in lowered for part in DARWIN_TRIPLE_PARTS): return DarwinTarget(triple)
        raise ValueError(f"Target operating system in {triple} is not supported.")

    @classmethod
    def host(cls):
        machine = platform.machine().lower().replace("amd64", "x86_64").replace("arm64", "aarch64")
        system = platform.system()
        if system == "Windows": return cls.from_triple(f"{machine}-pc-windows-msvc")
        if system == "Darwin": return cls.from_triple(f"{machine}-apple-darwin")
        if system == "Linux": return cls.from_triple(f"{machine}-unknown-linux-gnu")
        os_name = "solaris" if system == "SunOS" else system.lower()
        return cls.from_triple(f"{machine}-unknown-{os_name}")

    @property
    def architecture(self):
        return self.triple.split("-", 1)[0].lower().replace("amd64", "x86_64").replace("arm64", "aarch64")

    @property
    def call_home(self):
        return 0

    def utility_paths(self, data_dir: Path):
        if not self.utility_files: raise ValueError(f"Target {self.triple} has no OS utility implementation.")
        return tuple(data_dir / name for name in self.utility_files)

    def is_object_output(self, path: Path):
        return path.suffix.lower() in self.object_suffixes

    def linker_command(self, clang_path: Path, lld_path: Path, obj_path: Path, output_path: Path, backend: str):
        raise ValueError(f"Target {self.triple} has no native linker implementation.")


class WindowsTarget(CompilationTarget):
    source_variants = ("windows",)
    utility_files = ("win_utils.ll",)
    llc_options = ("-exception-model=wineh",)
    object_suffix = ".obj"

    @property
    def call_home(self):
        return 32 if self.architecture == "x86_64" else 0

    def linker_command(self, clang_path: Path, lld_path: Path, obj_path: Path, output_path: Path, backend: str):
        exe_path = output_path.parent / f"{output_path.stem}.exe"
        libraries = ("msvcrt.lib", "legacy_stdio_definitions.lib", "Dbghelp.lib", "gc.lib", "Ws2_32.lib", "bcrypt.lib")
        builtins = clang_path.parent / f"clang_rt.builtins-{self.architecture}.lib"
        return [lld_path, "-flavor", "link", obj_path, f"/out:{exe_path}", "/ignore:longsections", "/debug", *libraries, builtins]


class PosixTarget(CompilationTarget):
    source_variants = ("posix",)

    def linker_command(self, clang_path: Path, lld_path: Path, obj_path: Path, output_path: Path, backend: str):
        libraries = ("-lm", "-lgc") if backend == "gc" else ("-lm",)
        return clang_path, f"--target={self.triple}", f"-fuse-ld={lld_path.as_posix()}", obj_path, "-o", output_path, *libraries


class LinuxTarget(PosixTarget):
    source_variants = ("linux", "posix")
    utility_files = ("posix_utils.ll", "linux_utils.ll")


class DarwinTarget(PosixTarget):
    source_variants = ("darwin", "posix")
    utility_files = ("posix_utils.ll", "darwin_utils.ll")

    def utility_paths(self, data_dir: Path):
        bindings = "darwin_intel.ll" if self.architecture in ("x86_64", "x86_64h") else "darwin_apple.ll"
        return [*super().utility_paths(data_dir), data_dir / bindings]
