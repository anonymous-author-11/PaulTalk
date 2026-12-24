from collections import deque
from dataclasses import dataclass
from itertools import product

from hi import Nothing, Tuple, TypeParameter, Union
from utils import is_value_type
from xdsl.dialects.builtin import ArrayAttr, DictionaryAttr, StringAttr
from xdsl.ir import TypeAttribute


@dataclass(frozen=True)
class Condition:
    terms: frozenset[frozenset[TypeParameter]] = frozenset({frozenset()})

    @classmethod
    def references(cls, typ):
        if typ is None: return cls()
        if typ == Nothing() or is_value_type(typ): return cls(frozenset())
        if isinstance(typ, TypeParameter): return cls(frozenset({frozenset({typ})}))
        if not isinstance(typ, (Tuple, Union)): return cls()
        result = cls(frozenset())
        for member in typ.types: result |= cls.references(member)
        return result

    @classmethod
    def reduced(cls, terms):
        return cls(frozenset(term for term in terms if not any(other < term for other in terms)))

    def __and__(self, other):
        return self.reduced({left | right for left, right in product(self.terms, other.terms)})

    def __or__(self, other):
        return self.reduced(self.terms | other.terms)

    @classmethod
    def any(cls, conditions):
        result = cls(frozenset())
        for condition in conditions: result |= condition
        return result

    @property
    def unconditional(self):
        return frozenset() in self.terms

    @property
    def parameters(self):
        return frozenset().union(*self.terms)

    def active(self, values=()):
        return any(not term.intersection(values) for term in self.terms)

    def mapped(self, resolve):
        result = Condition(frozenset())
        for term in self.terms:
            mapped = Condition()
            for parameter in term: mapped &= self.references(resolve(parameter))
            result |= mapped
        return result


def value_cases(parameters):
    parameters = tuple(sorted(parameters, key=str))
    for flags in product((False, True), repeat=len(parameters)):
        yield frozenset(parameter for parameter, value in zip(parameters, flags) if value)


@dataclass(frozen=True)
class View:
    references: Condition = Condition()
    storage: Condition = Condition()
    typ: TypeAttribute | None = None


def reachability(facts, guards, sources):
    edges = {}
    for left, operator, right in facts:
        condition = guards.get((left, operator, right), Condition())
        edges.setdefault(left, []).append((right, condition))
        if operator == "==": edges.setdefault(right, []).append((left, condition))
    return {source: reachable(source, edges) for source in sources}


def reachable(source, edges):
    reached = {source: Condition()}
    pending = deque([source])
    while pending:
        current = pending.popleft()
        for target, condition in edges.get(current, ()):
            old = reached.get(target, Condition(frozenset()))
            new = old | (reached[current] & condition)
            if new == old: continue
            reached[target] = new
            pending.append(target)
    return reached


def encode_guards(guards):
    records = []
    for fact, condition in sorted(guards.items()):
        terms = [ArrayAttr(sorted(term, key=str)) for term in sorted(condition.terms, key=lambda term: str(sorted(term, key=str)))]
        records.append(DictionaryAttr({"fact": ArrayAttr([StringAttr(part) for part in fact]), "terms": ArrayAttr(terms)}))
    return ArrayAttr(records)


def decode_guards(records):
    guards = {}
    for item in records:
        fact = tuple(part.data for part in item.data["fact"])
        terms = frozenset(frozenset(term) for term in item.data["terms"])
        guards[fact] = Condition(terms)
    return guards
