from dataclasses import dataclass

from hi import Buffer, Coro, Coroutine, FatPtr, Function, Intersection, NoneAttr, Tuple, TypeAttribute, Union


@dataclass(frozen=True)
class TypeParam:
    name: str
    variance: int = 0


@dataclass(frozen=True)
class Bound:
    parameter: TypeAttribute
    upper: TypeAttribute


def check_variance(cls, methods=None, info=None):
    declared = dict(zip(cls.type_parameters, cls.definition.variances))
    if not any(declared.values()): return
    info = info or cls.info

    def check(typ, position, env, site):
        typ = env.simplify(typ)
        variance = declared.get(typ, 0)
        if variance and variance != position:
            marker = "+" if variance > 0 else "-"
            raise Exception(f"{info}: Unsafe variance: {marker}{typ.label.data} in {site}")
        if isinstance(typ, FatPtr) and typ.type_params != NoneAttr():
            variances = env.get_class(None, typ).definition.variances
            for arg, sign in zip(typ.type_params, variances): check(arg, position * sign, env, site)
        if isinstance(typ, (Tuple, Union, Intersection)):
            for member in typ.types: check(member, position, env, site)
        if isinstance(typ, (Function, Coroutine)):
            for param in typ.param_types: check(param, -position, env, site)
            check(typ.return_type, position, env, site)
            check(typ.yield_type, 0, env, site)
            handlers = typ.uses.data.values() if isinstance(typ, Function) else ()
            for handler in handlers: check(handler, -position, env, site)
        if isinstance(typ, Buffer): check(typ.elem_type, 0, env, site)
        if isinstance(typ, Coro): check(typ.input_type, 0, env, site)

    if methods is None:
        for parent in cls.direct_supertypes(): check(parent, 1, cls.type_env, "parent type")
        for bound in (bound for bounds in cls.definition.parent_bounds.values() for bound in bounds):
            check(bound.parameter, 1, cls.type_env, "parent bound")
            check(bound.upper, -1, cls.type_env, "parent bound")
        methods = [method for behavior in cls.behaviors for method in behavior.methods]
        methods = [method for method in methods if method.definition.name != "init" and not method.definition.name.startswith("_Self_")]
    for method in methods:
        name = method.definition.name
        for param in method.param_types(): check(param, -1, method.type_env, f"{name} parameter")
        check(method.return_type(), 1, method.type_env, f"{name} result")
        check(method.definition.yield_type, 0, method.type_env, f"{name} yield")
        for handler in method.definition.handler_types(method.type_env).values():
            check(handler, -1, method.type_env, f"{name} handler")
        for bound in method.resolved_bounds():
            check(bound.parameter, 1, method.type_env, f"{name} bound")
            check(bound.upper, -1, method.type_env, f"{name} bound")
