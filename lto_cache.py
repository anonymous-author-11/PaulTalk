import functools
import json
import re
import subprocess
from itertools import chain
from pathlib import Path

import yaml
from cache_files import publish, read_cache, store_bitcode, write_cache


SYMBOL = r'@(?:"([^"\n]+)"|([\w.$-]+))'
FUNCTION = re.compile(r'^define[^\n]*' + SYMBOL + r'\([^\n]*\{\n.*?^}', re.M | re.S)
CALL = re.compile(r'\b(?:call|invoke|callbr)\b[^\n]*?' + SYMBOL + r'\(')
EDGE = re.compile(r'^(Function:|  - Callee:)[ \t]*([^\r\n]+)', re.M)
VERSION = b"extracted-lto-entry-attributes-v3"


def functions(ir):
    return {match[1] or match[2]: match[0] for match in FUNCTION.finditer(ir)}


def calls(ir):
    return {name: {call[1] or call[2] for call in CALL.finditer(body)} for name, body in functions(ir).items()}


def reachable(edges, roots):
    visited = set()
    pending = list(roots)
    while pending:
        name = pending.pop()
        if name in visited: continue
        visited.add(name)
        pending.extend(edges.get(name, set()) - visited)
    return visited


@functools.cache
def symbol(raw):
    return yaml.load(raw, Loader=yaml.BaseLoader)


class LtoCache:
    def __init__(self, cache: Path, directory: Path, tools: Path, run):
        self.directory, self.tools, self.run = directory, tools, run
        directory.mkdir(parents=True, exist_ok=True)
        self.cache = cache
        self.manifest = cache / "current.json"
        record = read_cache(self.manifest)
        self.plan = json.loads(record) if record else None
        self.provider = cache / "source.bc"
        self.data = cache / "data.bc"
        self.library = cache / self.plan["library"] if self.plan else None
        if self.plan and not all(path.is_file() for path in (self.provider, self.data, self.library)): self.plan = None
        self.needed = set()

    def tool(self, name, *args, source=None):
        return self.run((self.tools / f"{name}.exe", *args), input_text=source)

    def remarks(self, stage):
        return self.directory / f"{stage}.yaml"

    def extract(self, source, names, destination):
        args = [source, *[f"--func={name}" for name in sorted(names)], "--recursive", "-o", destination]
        response = self.directory / "extract.rsp"
        response.write_text("\n".join(subprocess.list2cmdline([str(arg)]) for arg in args))
        self.tool("llvm-extract", "@" + str(response))

    def input(self, main, archive):
        self.base = self.tool("opt", main, "-S", "--strip-debug", "--discard-value-names", "-o", "-")
        self.archive = archive
        self.roots = set(functions(self.base))
        self.supplied = self.roots.copy()
        if self.plan is None: return None
        self.available = set(self.plan["functions"])
        self.small = set(self.plan["small"])
        wanted = (set(self.plan["imports"]) | self.small) & self.available - self.roots
        batch = self.directory / "imported.bc"
        self.extract(self.provider, wanted, batch)
        ir = self.tool("llvm-link", "-", batch, "-S", "-o", "-", source=self.base)
        ir = self.tool("llvm-link", "-", self.data, "--only-needed", "-S", "-o", "-", source=ir)
        self.supplied.update(functions(ir))
        return ir

    def trace(self, final):
        edges = {}
        for ir in (self.base, self.first, final):
            for name, targets in calls(ir).items(): edges.setdefault(name, set()).update(targets)
        self.requests = set()
        records = (self.remarks(stage).read_text().split("...\n") for stage in ("first", "second"))
        for record in chain.from_iterable(records):
            fields = EDGE.findall(record)
            if not fields: continue
            caller = symbol(fields[0][1])
            targets = {symbol(raw) for field, raw in fields if field == "  - Callee:"}
            edges.setdefault(caller, set()).update(targets)
            if re.search(r"^Name:\s+NoDefinition\s*$", record, re.M): self.requests.update(targets)
        self.imports = reachable(edges, self.roots) - self.roots
        self.supplied.update(functions(self.first))

    def link(self, ir):
        edges = calls(ir)
        requested = self.requests | (reachable(edges, self.roots & edges.keys()) - edges.keys())
        self.needed = (requested - self.supplied) & self.imports & self.available
        if self.needed: return None
        linked = self.tool("llvm-link", "-", self.library, "--only-needed", "-S", "-o", "-", source=ir)
        base = self.directory / "base.ll"
        base.write_text(self.base)
        linked = self.tool("llvm-link", "-", self.data, base, "--only-needed", "-S", "-o", "-", source=linked)
        complete = self.tool("llvm-link", "-", self.provider, "--only-needed", "-S", "-o", "-", source=linked)
        self.needed = functions(complete).keys() - functions(linked).keys()
        return None if self.needed else linked

    def save(self, ir, runtime):
        if self.plan is None:
            merged = self.directory / "merged.bc"
            self.tool("llvm-link", self.archive, "-o", merged)
            # Promote once so extracted bodies and data use the same symbol identities.
            provider = self.directory / "source.bc"
            data = self.directory / "data.bc"
            self.tool("llvm-extract", merged, "--delete", "-o", provider)
            self.tool("llvm-extract", provider, "--delete", "--rfunc=.*", "-o", data)
            publish(provider, self.provider)
            publish(data, self.data)
            bodies = functions(self.tool("opt", self.provider, "-S", "-o", "-"))
            self.available = set(bodies)
            self.small = {name for name, body in bodies.items() if len(re.findall(r"^  \S", body, re.M)) == 1}
        names = self.available | set(functions("\n".join(path.read_text() for path in runtime)))
        visible = self.directory / "visible.bc"
        self.tool("llvm-extract", "-", "--delete", "-o", visible, source=ir)
        extracted = self.directory / "extracted.bc"
        self.extract(visible, names & functions(ir).keys(), extracted)
        cached = self.tool("llvm-link", extracted, visible, "--only-needed", "-S", "-o", "-")
        # Keep optimizer-created private specializations private when linking the cache.
        headers = {name: body.splitlines()[0] for name, body in functions(ir).items()}
        for name, body in functions(cached).items():
            original = headers.get(name, "")
            if not original.startswith(("define internal ", "define private ")) or " unnamed_addr " not in original: continue
            header = body.splitlines()[0]
            cached = cached.replace(header, re.sub(r"^define (?:hidden |dso_local )*", "define internal ", header), 1)
        artifact = self.directory / "optimized.bc"
        self.tool("opt", "-", "-o", artifact, source=cached)
        self.library = store_bitcode(artifact, self.cache / "objects")
        plan = dict(imports=sorted(self.imports | self.needed), functions=sorted(self.available), small=sorted(self.small))
        plan["library"] = self.library.relative_to(self.cache).as_posix()
        write_cache(self.manifest, json.dumps(plan).encode())
