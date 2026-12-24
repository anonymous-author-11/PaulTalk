from collections import defaultdict
from contextlib import contextmanager
from itertools import product, chain, combinations
import os
import random
import re

from xdsl.dialects import cf
from xdsl.ir import Block, Region

from hi import *
from mid import *
from qualified_names import hash_id


@contextmanager
def environment(**values: str):
    # Clearing and restoring os.environ drops unrelated empty values on Windows.
    prior = {name: os.environ.get(name) for name in values}
    try:
        os.environ.update(values)
        yield
    finally:
        for name, value in prior.items():
            if value is None: os.environ.pop(name, None)
            else: os.environ[name] = value


def duplicates(mylist):
    D = defaultdict(list)
    for i, item in enumerate(mylist):
        D[item].append(i)
    D = {k:v for k,v in D.items() if len(v)>1}
    return D

def type_index(outer_type, inner_type):
    if outer_type == inner_type: return []
    if isinstance(outer_type, FatPtr): items = outer_type.type_params.data
    elif isinstance(outer_type, Tuple) or isinstance(outer_type, Union): items = outer_type.types.data
    elif isinstance(outer_type, Function): items = outer_type.signature_types
    elif isinstance(outer_type, Coro): items = [outer_type.input_type]
    elif isinstance(outer_type, Buffer): items = [outer_type.elem_type]
    else: raise Exception(f"{inner_type} is not in {outer_type}")
    i, t = next((i, t) for (i, t) in enumerate(items) if inner_type in get_nested_type_parameters(t))
    #print(f"index of {inner_type} in {outer_type} is {[i, *type_index(t, inner_type)]}")
    return [i, *type_index(t, inner_type)]

def get_nested_type_parameters(typ):
    if isinstance(typ, (TypeParameter, SelfType)): return [typ]
    if isinstance(typ, Coro): return get_nested_type_parameters(typ.input_type)
    if isinstance(typ, Buffer): return get_nested_type_parameters(typ.elem_type)
    if isinstance(typ, Union) or isinstance(typ, Tuple):
        return [*chain.from_iterable(get_nested_type_parameters(t) for t in typ.types.data)]
    if isinstance(typ, Function):
        types = typ.signature_types
        return [*chain.from_iterable(get_nested_type_parameters(t) for t in types)]
    if not isinstance(typ, FatPtr) or typ.type_params == NoneAttr(): return []
    return [*chain.from_iterable(get_nested_type_parameters(t) for t in typ.type_params.data)]

def id_hierarchy(typ, ambient_types):
    if isinstance(typ, (TypeParameter, SelfType)):
        if typ not in ambient_types: return id_hierarchy(Any(), ambient_types)
        return ArrayAttr([IntegerAttr.from_int_and_width(ambient_types.index(typ), 32)])
    if isinstance(typ, Union) or isinstance(typ, Tuple):
        return ArrayAttr([typ.symbol(), *[id_hierarchy(t, ambient_types) for t in typ.types.data]])
    if isinstance(typ, Buffer):
        return ArrayAttr([typ.symbol(), id_hierarchy(typ.elem_type, ambient_types)])
    if isinstance(typ, Coro):
        return ArrayAttr([typ.symbol(), id_hierarchy(typ.input_type, ambient_types)])
    if isinstance(typ, Function):
        types = typ.signature_types
        return ArrayAttr([typ.symbol(), *[id_hierarchy(t, ambient_types) for t in types]])
    if not isinstance(typ, FatPtr) or typ.type_params == NoneAttr():
        return ArrayAttr([typ.symbol()])
    return ArrayAttr([typ.symbol(), *[id_hierarchy(t, ambient_types) for t in typ.type_params.data]])

def primitive_name(typ: Integer | Float | Bool) -> str:
    # Integer method symbols use siN/uiN. Other scalars use their PaulTalk names.
    return str(typ) if isinstance(typ, Integer) else type_name(typ)

def type_name(typ):
    if isinstance(typ, SelfType): return "Self_" + type_name(typ.upper())
    if isinstance(typ, TypeParameter): return clean_name(f"{typ.owner_id.data}_{typ.label.data}_subtype")
    if isinstance(typ, FatPtr): return clean_name("_".join([typ.symbol().data, *([] if typ.type_params == NoneAttr() else [type_name(t) for t in typ.type_params.data])]))
    if isinstance(typ, Buffer): return clean_name(f"{typ.symbol().data}_{type_name(typ.elem_type)}")
    if isinstance(typ, Function) or isinstance(typ, Coroutine):
        parts = [typ.symbol().data, type_name(typ.return_type), *[type_name(t) for t in typ.param_types.data]]
        if isinstance(typ, Function) and typ.uses.data:
            parts.extend(["uses", *(f"{name}_{type_name(value)}" for name, value in typ.uses.data.items())])
        return clean_name("_".join(parts))
    if isinstance(typ, Union) or isinstance(typ, Tuple): return clean_name("_".join([typ.symbol().data, *[type_name(t) for t in typ.types.data]]))
    return clean_name(f"{typ}")

def name_hierarchy(typ):
    if isinstance(typ, SelfType): return ArrayAttr([StringAttr(type_name(typ))])
    if isinstance(typ, Union) or isinstance(typ, Tuple):
        return ArrayAttr([StringAttr(type_name(typ)), *[name_hierarchy(t) for t in typ.types.data]])
    if isinstance(typ, Buffer): return ArrayAttr([StringAttr(type_name(typ)), name_hierarchy(typ.elem_type)])
    if isinstance(typ, Coro): return ArrayAttr([StringAttr(type_name(typ)), name_hierarchy(typ.input_type)])
    if isinstance(typ, Function):
        types = typ.signature_types
        return ArrayAttr([StringAttr(type_name(typ)), *[name_hierarchy(t) for t in types]])
    if not isinstance(typ, FatPtr) or typ.type_params == NoneAttr(): return ArrayAttr([StringAttr(type_name(typ))])
    return ArrayAttr([StringAttr(type_name(typ)), *[name_hierarchy(t) for t in typ.type_params.data]])

def clean_param_names(params):
    return clean_name("_".join(f"{param.name}{type_name(param._type)}" for param in params))

replacements = {" ":"_", "@":"","[":"","]":"",",":".","->":"to","|":"or","(":"_",")":"_","<:":"subtype","\\":"_bslash_","C:":"C"}
repl_pattern = re.compile('|'.join(f'(?:{re.escape(k)})' for k in replacements))

def clean_name(name):
    return repl_pattern.sub(lambda m: replacements[m.group()], name)

def normalize_constraint_name(name: str) -> str:
    if name.startswith("@"): name = "self." + name[1:]
    if name.startswith("$"): name = "self." + name
    return name.replace(".@", ".")

def random_letters(n):
    return "".join(random.choices('abcdefghijklmnopqrstuvwxyz', k=n))

def vtable_buffer_size():
    return 10

def is_builtin(typ):
    types = { Integer, Float, Bool, Nil, Any, Buffer, Coro, Coroutine, Function, Tuple }
    if typ in builtin_types.values(): return True
    for t in types:
        if isinstance(typ, t): return True
    return False

def is_value_type(typ):
    value_types = { Integer, Float, Bool, Nil }
    for t in value_types:
        if isinstance(typ, t): return True
    if isinstance(typ, Tuple):
        return all(is_value_type(t) for t in typ.types.data)
    if isinstance(typ, Union):
        return all(is_value_type(t) for t in typ.types.data)
    return False

def contains_coro(typ):
    if isinstance(typ, (Union, Tuple)): return any(contains_coro(member) for member in typ.types)
    if isinstance(typ, Buffer): return contains_coro(typ.elem_type)
    return isinstance(typ, Coro)

builtin_types = {
    "bool_typ":Bool(),
    "i1_typ":Integer(1), "i8_typ":Integer(8), "i16_typ":Integer(16), "i32_typ":Integer(32), "i64_typ":Integer(64), "i128_typ":Integer(128),
    "u1_typ":Integer.unsigned(1), "u8_typ":Integer.unsigned(8), "u16_typ":Integer.unsigned(16), "u32_typ":Integer.unsigned(32),
    "u64_typ":Integer.unsigned(64), "u128_typ":Integer.unsigned(128),
    "f16_typ":Float(16), "f32_typ":Float(32), "f64_typ":Float(), "nil_typ":Nil(), "any_typ":Any(), "nothing_typ":Nothing(),
    "coroutine_typ":Coroutine([ArrayAttr([]), Nothing(), Nothing()]), "function_typ":Function.make([], Nothing(), Nothing()),
    "coro_typ":Coro(),
    "buffer_typ":Buffer([Nothing()]), "tuple_typ":Tuple([ArrayAttr([])]), "union_typ":Union.from_list([IntegerType(8)])
}

# Determine if a type is not an algebraic data type
def is_non_algebraic(typ: TypeAttribute) -> bool:
    return ((not isinstance(typ, Union)) and (not isinstance(typ, Intersection)))
