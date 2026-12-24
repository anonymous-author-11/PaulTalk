"""Resolve the methods and storage exposed by a class's forwarding clauses."""

from functools import cached_property
from itertools import chain

from hi import FatPtr, NoneAttr
from scope import Constraints, TypeEnvironment
from utils import normalize_constraint_name


class ForwardTarget:
    def __init__(self, owner, site):
        self.owner = owner
        self.site = site
        self.name = site.name
        field = next((f for f in owner.field_declarations if f.name == site.name), None)
        if field is None: raise ValueError(f"{site.info}: Unknown field '{site.name}'.")
        env = owner.type_env
        self.typ = field.type(env)
        if not isinstance(self.typ, FatPtr):
            raise ValueError(f"{site.info}: Expected a non-null class type for '{site.name}'.")
        self.source = env.get_class(site.info, self.typ)
        self.types = TypeEnvironment(env)
        if self.typ.type_params == NoneAttr(): return
        for formal, actual in zip(self.source.type_parameters, self.typ.type_params):
            self.types.add_alias(formal, actual)

    def methods(self):
        for behavior in self.source.instance_behaviors():
            if behavior.name == "init": continue
            yield from self.variants(behavior)

    def variants(self, behavior):
        for method in behavior.methods:
            origin = method.definition.defining_class.cls
            paths = self.source.conditions().get(origin.type().symbol(), [()])
            for path in paths: yield method.forward(self, behavior, (*path, *method.resolved_bounds()))

    def contract(self, wrapper):
        args = wrapper.param_types()
        facts = Constraints()
        for arm in wrapper.behavior.methods:
            if arm is not wrapper.original and not arm.may_apply(self.typ, args, self.types): continue
            types = TypeEnvironment(self.types)
            for original, local in zip(arm.type_params, wrapper.type_params): types.add_alias(original, local)
            mapping = wrapper.parameter_mapping(arm.definition)
            mapping["self"] = normalize_constraint_name(self.name)
            facts = facts.union(arm.constraints().specialize(types.simplify).map(mapping))
        for param, typ in zip(wrapper.params, args): self.project(facts, param.name, typ)
        return facts

    def project(self, facts, name, typ):
        # An overlapping overload may refer to a region absent from this
        # signature. The call supplies that region from the enclosing argument.
        paths = [n for n in facts.names() if n.startswith(name + ".")]
        if not paths: return
        visible = self.types.region_layout(name, typ).names
        for path in paths:
            if path in visible: continue
            roots = (n for n in visible if path.startswith(n + "."))
            facts.merge_regions(path, max(roots, key=len, default=name))


class Forwarding:
    def __init__(self, owner):
        self.owner = owner
        self.targets = {}
        self.fields = {}
        self.regions = Constraints()
        self.expanding = False
        for site in owner.definition.forwards:
            if site.name in self.targets: raise ValueError(f"{site.info}: Already forwarding '{site.name}'.")
            self.targets[site.name] = ForwardTarget(owner, site)
        for typ in owner.declared_parents():
            if isinstance(typ, FatPtr): self.bind(typ)

    def bind(self, typ):
        env = self.owner.type_env
        matches = [target for target in self.targets.values() if env.subtype(target.typ, typ)]
        if not matches: return
        if len(matches) > 1: raise ValueError(f"{self.owner.info}: Two forwarding targets for {typ}.")
        target, = matches
        parent = env.get_class(target.site.info, typ)
        for name in parent.all_regions(): self.bind_region(target, name)
        bases = (parent, *parent.my_ordering())
        for field in chain.from_iterable(base.field_declarations for base in bases):
            self.fields[field.name] = target, parent
            self.bind_region(target, field.name)

    def bind_region(self, target, name):
        suffix = normalize_constraint_name(name).removeprefix("self.")
        self.regions.add((name, "==", f"{target.name}.{suffix}"))

    @cached_property
    def methods(self):
        if self.expanding: raise ValueError(f"{self.owner.info}: Cyclic forwarding.")
        self.expanding = True
        try:
            return self.expand()
        finally:
            self.expanding = False

    def expand(self):
        own = self.owner.definition.method_definitions
        result = own.copy()
        parents = self.owner.parents_methods()
        for method in chain.from_iterable(target.methods() for target in self.targets.values()):
            matches = [m for m in result if self.same_domain(m, method)]
            if self.covered(method, matches, own): continue
            base = next((p for p in parents if self.same_domain(p, method)), None)
            method.complete(base)
            method.variant = len(matches)
            result.append(method)
        return result

    def covered(self, method, matches, own):
        for prior in matches:
            if prior in own and not prior.bounds: return True
            if tuple(self.owner.resolve_path(prior.bounds)) != method.bounds: continue
            if prior in own or prior.target is method.target: return True
            raise ValueError(f"{method.info}: Two targets supply it. Implement '{method.name}' explicitly.")
        return False

    def same_domain(self, first, second):
        if first.name != second.name or first.arity != second.arity: return False
        if len(first.type_params) != len(second.type_params): return False
        env = TypeEnvironment(self.owner.type_env)
        for a, b in zip(first.type_params, second.type_params):
            env.add_alias(a, b)
            env.add_alias(FatPtr.basic(a.label.data), b)
        return [env.simplify(t) for t in first.param_types()] == second.param_types()
