"""Inputs for separately compiling bootstrap modules and individual routines."""

import hashlib
import json
from dataclasses import dataclass
from itertools import chain

from lark import Tree

from parser import CSTTransformer, parse_tree


def digest(data):
    return hashlib.sha256(data).hexdigest()


DECLARATIONS = {"import_statement", "export_statement", "no_export_statement", "module_statement",
                "alias", "class_def", "function_def", "extern_def"}
IMPORT_DECLARATIONS = {"import_statement", "export_statement", "no_export_statement", "module_statement"}


def import_header(path):
    source = path.read_text(encoding="utf-8")
    nodes = (node for node in parse_tree(path).iter_subtrees() if node.data in IMPORT_DECLARATIONS)
    parts = [source[node.meta.start_pos:node.meta.end_pos] for node in nodes]
    return digest(json.dumps(parts).encode())


def without_bodies(source, blocks):
    parts = []
    offset = 0
    for block in sorted(blocks, key=lambda node: node.meta.start_pos):
        parts.extend((source[offset:block.meta.start_pos], "{}"))
        offset = block.meta.end_pos
    parts.append(source[offset:])
    return digest("".join(parts).encode())


@dataclass
class Pieces:
    interface: str
    declarations: str
    rest: str
    functions: dict[str, str]
    eligible: bool

    @classmethod
    def read(cls, path):
        text = path.read_text(encoding="utf-8")
        nodes = [statement.children[0] for statement in parse_tree(path).children]
        classes = [node for node in nodes if node.data == "class_def"]
        class_text = list(chain.from_iterable((n.meta.line, text[n.meta.start_pos:n.meta.end_pos]) for n in classes))
        blocks = []
        observed = []
        for method in cls.methods(classes):
            block = cls.block(method)
            if not block or cls.nested_declaration(block): continue
            definition = CSTTransformer(path).transform(method)
            if definition.name == "init": continue
            if definition.may_construct: observed.append(block)
            else: blocks.append(block)
        functions = {}
        eligible = all(node.data in DECLARATIONS for node in nodes)
        for node in nodes:
            if node.data != "function_def": continue
            block = cls.block(node)
            name = str(node.children[1].children[0])
            body = text[block.meta.start_pos:block.meta.end_pos]
            functions[name] = digest(f"{block.meta.line}:{body}".encode())
            if cls.nested_declaration(block): eligible = False
            else: blocks.append(block)
        declarations = without_bodies(text, [*blocks, *observed])
        return cls(without_bodies(text, blocks), declarations, digest(json.dumps(class_text).encode()), functions, eligible)

    @staticmethod
    def methods(classes):
        groups = (node.children[-1] for node in classes)
        members = chain.from_iterable(group.children for group in groups if isinstance(group, Tree))
        return (node for node in members if isinstance(node, Tree) and node.data == "method_def")

    @staticmethod
    def block(node):
        return next((c for c in node.children if isinstance(c, Tree) and c.data == "block"), None)

    @staticmethod
    def nested_declaration(block):
        return any(stmt.data in DECLARATIONS for stmt in block.iter_subtrees())


class ModuleInputs:
    """Without a read record, keep the whole interface. With a checked module's
    read set, ordinary calls depend on declarations; inherited construction checks
    additionally depend on the bodies they inspected in the declaring module.
    """

    def __init__(self, graph, config, generation, identities, interfaces, declarations, module_stamp):
        self.graph = graph
        self.config = config
        self.generation = generation
        self.module_stamp = module_stamp
        self.with_bodies = {}
        self.declarations = {}
        for path, identity in identities.items():
            edges = sorted(set(map(str, graph.successors(path))))
            self.with_bodies[path] = digest(json.dumps([str(path), identity, interfaces[path], edges]).encode())
            self.declarations[path] = digest(json.dumps([str(path), identity, declarations[path], edges]).encode())

    def key(self, path, reads=None):
        deps = self.graph.descendants(path)
        keys = [self.with_bodies[p] if reads is None or str(p) in reads else self.declarations[p] for p in deps]
        key = json.dumps([self.config, self.generation, self.with_bodies[path], sorted(keys)]).encode()
        return digest(key + self.module_stamp(path))
