from lark import Transformer, v_args, Lark, Token
from lark_cython.lark_cython import Token as CythonToken
import lark_cython
from AST import *
from hi import *
from mid import *
from lark.exceptions import UnexpectedToken
from xdsl.ir import Block, Region
from xdsl.dialects.builtin import IntegerType, IntegerAttr, NoneAttr, Signedness, ArrayAttr
from utils import *
from pathlib import Path
import ast
import io
from cache_files import write_cache
from filelock import FileLock
from scope import Constraints, RegionAnnotation
from type_bounds import Bound, TypeParam
import sys
from import_resolution import resolve_import_target, source_directories

DIR_PATH = Path(__file__).parent.resolve()
GRAMMAR_PATH = DIR_PATH / "data_files/grammar.lark"
CACHED_GRAMMAR_PATH = DIR_PATH / "data_files/grammar.pkl"

OPERATORS = {
    "+":"ADD", "-":"SUB", "*":"MUL", "/":"DIV", "^":"POW", "%":"MOD", "<<":"LSHIFT", ">>":"RSHIFT",
    "bit_and":"bit_and", "bit_or":"bit_or", "bit_xor":"bit_xor",
    "==":"EQ", "!=":"NEQ", "<":"LT", ">":"GT", "<=":"LE", ">=":"GE", "[]":"index", "[]=":"set_index",
}

def get_cached_parser():
    with FileLock(str(CACHED_GRAMMAR_PATH) + ".lock"), open(CACHED_GRAMMAR_PATH, "rb") as grammar:
        cached_parser = Lark.load(grammar)
    return cached_parser

def get_fresh_parser():
    with open(GRAMMAR_PATH, "r") as f: grammar = f.read()
    fresh_parser = Lark(grammar, parser='lalr', lexer='contextual', propagate_positions=True, _plugins=lark_cython.plugins)
    buffer = io.BytesIO()
    fresh_parser.save(buffer)
    write_cache(CACHED_GRAMMAR_PATH, buffer.getvalue())
    return fresh_parser

def get_parser():
    if CACHED_GRAMMAR_PATH.exists() and CACHED_GRAMMAR_PATH.stat().st_mtime >= GRAMMAR_PATH.stat().st_mtime:
        return get_cached_parser()
    return get_fresh_parser()

parser = get_parser()
parsed = {}
parsed_trees = {}
parsed_versions = {}

def make_qualified_type(name: QualifiedName, file_path: Path, types=None):
    return QualifiedType.make(file_path, name.parts, types)

def resolve_basic_type(type_name, type_map):
    return type_map.get(type_name.value, FatPtr.basic(type_name.value))

def check_accessor_spelling(method, grouped, forms):
    if not isinstance(method, (Getter, Setter)): return
    if forms.setdefault(type(method), grouped) == grouped: return
    word = "getter" if isinstance(method, Getter) else "setter"
    raise SyntaxError(f"Parsing Error: {method.info}: Cannot mix '{word}' and '{word}s' in one class.")

def is_token_type(value, token_type: str) -> bool:
    return isinstance(value, (Token, CythonToken)) and value.type == token_type

def parse_tree(file_path):
    file_path = Path(file_path).resolve()
    return _parse_tree(file_path)

def _parse_tree(file_path):
    # Callers normalize the path; source freshness must still be checked each time.
    stat = file_path.stat()
    version = (stat.st_mtime_ns, stat.st_size)
    if parsed_versions.get(file_path) != version:
        parsed.pop(file_path, None)
        parsed_trees.pop(file_path, None)
        parsed_versions[file_path] = version
    try:
        if file_path in parsed_trees: return parsed_trees[file_path]
        with open(file_path, encoding='utf-8') as f: import_text = f.read()
        tree = parser.parse(import_text)
        parsed_trees[file_path] = tree
        return tree
    except UnexpectedToken as e:
        error_message = format_parser_error(e, file_path)
        raise Exception(f"Parsing Error:\n\n{error_message}") from None

def module_declaration(file_path):
    declaration = next(parse_tree(file_path).find_data("module_statement"), None)
    if not declaration: return None
    name = next(declaration.find_data("qualified_ident"))
    return tuple(str(token) for token in name.scan_values(lambda value: isinstance(value, (Token, CythonToken))))

def parse(file_path) -> AST:
    file_path = Path(file_path).resolve()
    tree = _parse_tree(file_path)
    if file_path in parsed: return parsed[file_path]
    program = CSTTransformer(file_path).transform(tree)
    parsed[file_path] = program
    return program

def format_parser_error(exc: UnexpectedToken, file_path: Path) -> str:
    """Formats a Lark UnexpectedToken exception into a user-friendly error message."""
    line = source_line_number(exc)
    column = exc.column
    unexpected_token = exc.token.value
    expected_tokens = ", ".join(exc.expected) # Join expected tokens for readability

    error_message = f"File '{file_path}', Line {line}, Column {column}:\n"
    error_message += f"  Grammar Error: Unexpected token '{unexpected_token}'.\n"
    error_message += f"  Expected one of: {expected_tokens}\n"

    return error_message

def source_line_number(token):
    return token.line

@dataclass(frozen=True)
class PostfixChain:
    base: object
    attrs: tuple[str, ...] = ()

@dataclass
class TypedCallSuffix:
    name: str
    types: tuple[TypeAttribute, ...]
    args: list[Expression]


@dataclass(frozen=True)
class Parent:
    typ: TypeAttribute
    bounds: tuple[Bound, ...]


def duplicate_method(owner, method, params):
    types = ", ".join(map(str, params))
    raise Exception(f"{owner.info}: {owner.name}.{method.name}({types}) is defined multiple times")


@dataclass(frozen=True)
class RegionClause:
    facts: Constraints
    additive: bool

@v_args(inline=True)
class CSTTransformer(Transformer):

    def __init__(self, file_path):
        super().__init__()
        self.file_path = file_path

    def line_number(self, token):
        return source_line_number(token)
    
    def start(self, *statements):
        node_info = NodeInfo(None, self.file_path, 0)
        body = []
        for stmt in statements:
            if isinstance(stmt, list): body.extend(stmt)
            elif stmt is not None: body.append(stmt)
        return Program(node_info, tuple(body))

    def module_statement(self, qualified_name):
        node_info = NodeInfo(None, self.file_path, qualified_name.line_number)
        return ModuleDecl(node_info, qualified_name)

    def statement(self, stmt):
        return stmt

    def extern_def(self, deff, name, params, elipsis, return_type, yield_type, constraints):
        node_info = NodeInfo(None, self.file_path, self.line_number(name))
        constraints = constraints if constraints else Constraints()
        return ExternDef(node_info, name.value, constraints, params or [], len(params or []), return_type, yield_type or DEFAULT_YIELD_TYPE)

    def function_def(self, deff, name, params, return_type, yield_type, uses, body, constraints):
        node_info = NodeInfo(None, self.file_path, self.line_number(name))
        constraints = constraints if constraints else Constraints()
        args = (node_info, name.value, constraints, params or [], len(params or []), return_type, yield_type or DEFAULT_YIELD_TYPE)
        return FunctionDef(*args, body, False, uses=uses)

    def uses_addition(self):
        return True

    def uses_clause(self, addition, params):
        if addition: params = (*default_uses(NodeInfo(None, self.file_path, 0)), *params)
        repeated = duplicates([param.name for param in params])
        if repeated: raise Exception(f"Duplicate handlers in uses clause: {', '.join(repeated)}.")
        return sorted(params, key=lambda param: param.name)

    def handler_binding(self, name, value):
        info = NodeInfo(None, self.file_path, self.line_number(name))
        return HandlerBinding(info, name.value, value)

    def handle_statement(self, body, *bindings):
        repeated = duplicates([binding.name for binding in bindings])
        if repeated: raise Exception(f"Duplicate handlers in with clause: {', '.join(repeated)}.")
        if isinstance(body, Expression): body = self.block(self.expression_statement(body))
        return HandleScope(bindings[0].info, body, list(bindings))

    def abstract(self):
        return True

    def method_name(self, name):
        if "=" in name.value: return "_set_" + name.value.replace("=","")
        return name.value

    def method_body(self, may_omit, deff, body):
        if body: return body
        node_info = NodeInfo(None, self.file_path, self.line_number(deff))
        if may_omit: return BlockNode(node_info, [])
        raise Exception(f"{node_info}: Non-abstract method must have a body.")

    def method_def(self, abstract, deff, name, type_params, params, return_type, yield_type, uses, bounds, body, constraints):
        ty = AbstractMethodDef if abstract else MethodDef
        node_info = NodeInfo(None, self.file_path, self.line_number(deff))
        body = self.method_body(abstract or name == "init", deff, body)
        method = ty(node_info, name, body, params, None, type_params, return_type, yield_type)
        method.bounds = bounds or []
        if uses is not None: method.uses = uses
        return self.attach_contract(method, constraints)

    def getters(self, field, *fields):
        return [self.getter(field), *(self.getter(f) for f in fields)]

    def setters(self, field, *fields):
        return [self.setter(field), *(self.setter(f) for f in fields)]

    def forwarding(self, *fields):
        return [ForwardField(NodeInfo(None, self.file_path, self.line_number(f)), f.value) for f in fields]

    def getter(self, field):
        node_infos = [NodeInfo(None, self.file_path, self.line_number(field)) for i in range(5)]
        name = field.value.replace("@","")
        field_id = Identifier(node_infos[0], field.value)
        ret = ReturnValue(node_infos[1], field_id)
        body = BlockNode(node_infos[2], [ret])
        constraints = Constraints({("ret", "==", field.value.replace("@", "self."))})
        return self.attach_contract(Getter(node_infos[4], name, body), RegionClause(constraints, False))

    def setter(self, field):
        node_infos = [NodeInfo(None, self.file_path, self.line_number(field)) for i in range(7)]
        name = "_set_" + field.value.replace("@","")
        param = VarDecl(node_infos[0], "value", None)
        field_id = Identifier(node_infos[1], field.value)
        value_id = Identifier(node_infos[2], "value")
        assignment = Assignment(node_infos[3], field_id, value_id)
        body = BlockNode(node_infos[4], [assignment])
        constraints = Constraints(({(field.value.replace("@", "self."), "==", "value")}))
        return self.attach_contract(Setter(node_infos[6], name, body, params=[param]), RegionClause(constraints, False))

    def operator(self, op):
        return "_" + OPERATORS[op.value]

    def operator_def(self, abstract, deff, translated_op, type_params, params, return_type, yield_type, uses, bounds, body, constraints):
        ty = AbstractMethodDef if abstract else MethodDef
        node_info = NodeInfo(None, self.file_path, self.line_number(deff))
        body = self.method_body(abstract, deff, body)
        method = ty(node_info, translated_op, body, params, None, type_params, return_type, yield_type)
        method.bounds = bounds or []
        if uses is not None: method.uses = uses
        return self.attach_contract(method, constraints)

    def class_method_def(self, abstract, deff, self_tok, name, type_params, params, result, yields, uses, bounds, body, constraints):
        ty = AbstractClassMethodDef if abstract else ClassMethodDef
        node_info = NodeInfo(None, self.file_path, self.line_number(name))
        body = self.method_body(abstract, deff, body)
        method = ty(node_info, "_Self_" + name.value, body, params, None, type_params, result, yields)
        method.bounds = bounds or []
        if uses is not None: method.uses = uses
        return self.attach_contract(method, constraints)

    def attach_contract(self, method, clause):
        if clause is None: return method
        method._constraints = clause.facts
        if method.name != "init": method.inherit_contract = clause.additive
        return method

    def integer_methods(self, info, typ):
        def method(name, result, value, params=()):
            node = NodeInfo.from_info(info, name)
            body = BlockNode(node, [ReturnValue(NodeInfo.from_info(node, "return"), value)])
            return ClassMethodDef(node, "_Self_" + name, body, list(params), return_type=result)

        width = IntegerLiteral(NodeInfo.from_info(info, "width"), typ.bitwidth, 32)
        signed = BoolLiteral(NodeInfo.from_info(info, "signed"), typ.signedness.data == Signedness.SIGNED)
        value = Identifier(NodeInfo.from_info(info, "bits"), "value")
        cast = As(NodeInfo.from_info(info, "from_bits"), value, typ, force=True)
        param = VarDecl(NodeInfo.from_info(info, "value"), "value", Integer.unsigned(128))
        return [method("width", Integer(32), width), method("is_signed", Bool(), signed),
                method("from_bits", FatPtr.basic("Self"), cast, [param])]

    def parent(self, typ, bounds=()):
        return Parent(typ, tuple(bounds))

    def parent_list(self, *parents):
        return parents

    def class_def(self, cls, name, parameters, parents, bound_list, fields, region_constraints, methods):
        primitive = isinstance(name, (Integer, Float, Bool))
        if isinstance(name, QualifiedType):
            raise Exception(f"Line {self.line_number(cls)}: Class names cannot be qualified.")
        if type(name) in (Buffer, Coro, Coroutine, Tuple):
            raise Exception(f"Line {self.line_number(cls)}: Class name {type(name).__name__} is reserved.")
        if not isinstance(name, FatPtr) and not primitive:
            raise Exception(f"Line {self.line_number(cls)}: Invalid class name.")
        class_name = primitive_name(name) if primitive else name.cls.data
        if class_name in {"Buffer", "Coro", "Coroutine", "Self", "Tuple"}:
            raise Exception(f"Line {self.line_number(cls)}: Class name {class_name} is reserved.")
        parameters = parameters or []
        if primitive and parameters:
            raise Exception(f"Line {self.line_number(cls)}: Primitive types cannot have type parameters")
        if len({param.name for param in parameters}) != len(parameters):
            raise Exception(f"Line {self.line_number(cls)}: Duplicate type parameter")
        type_parameters = [TypeParameter.make(param.name, class_name) for param in parameters]
        supertype_list = [parent.typ for parent in parents or ()]
        valid_supertype = lambda typ: isinstance(typ, FatPtr) or isinstance(typ, QualifiedType)
        if supertype_list and any(not valid_supertype(typ) for typ in supertype_list):
            offender = next(typ for typ in supertype_list if not valid_supertype(typ))
            raise Exception(f"Line {self.line_number(cls)}: Cannot extend {offender}")
        region_constraints = region_constraints if region_constraints else Constraints()
        region_fields = [f for f in fields if is_named_fatptr(f._type, "Region")]
        regions = [f.name for f in region_fields]
        fields = [f for f in fields if not is_named_fatptr(f._type, "Region")]
        
        direct_supertypes = [Any()] if class_name == "Object" else supertype_list
        node_info = NodeInfo(None, self.file_path, self.line_number(cls))
        targets = [method for method in methods if isinstance(method, ForwardField)]
        methods = [method for method in methods if not isinstance(method, ForwardField)]
        if isinstance(name, Integer): methods = [*methods, *self.integer_methods(node_info, name)]
        definition = PrimitiveDef if primitive else ClassDef
        class_def = definition(node_info, class_name, type_parameters, direct_supertypes, fields, regions, region_constraints, methods)
        class_def.forwards = targets
        class_def.region_views = {f.name: f._type.type_params.data[0] for f in region_fields if f._type.type_params != NoneAttr()}
        class_def.bounds = bound_list or []
        class_def.parent_bounds = {parent.typ: parent.bounds for parent in parents or () if parent.bounds}
        class_def.variances = tuple(param.variance for param in parameters)
        if primitive: class_def.native_type = name

        for field in fields:
            field.defining_class = class_def

        for method in methods:
            method.defining_class = class_def
            owner = f"{class_name}.{method.mangled_name}"
            method.type_params = [TypeParameter.make(ident.value, owner) for ident in method.type_params]
            if isinstance(method, Getter):
                field_name = "@" + method.name
                m_fields = [field for field in fields if field.name == field_name]
                if len(m_fields) != 1:
                    raise Exception(f"Line {self.line_number(cls)}: Class {class_name} has no field {field_name}")
                method._return_type = m_fields[0]._type
            if isinstance(method, Setter):
                field_name = "@" + method.name.replace("_set_", "")
                m_fields = [field for field in fields if field.name == field_name]
                if len(m_fields) != 1:
                    raise Exception(f"Line {self.line_number(cls)}: Class {class_name} has no field {field_name}")
                method.params[0]._type = m_fields[0]._type

        variants = {}
        for method in methods:
            params = tuple(param._type for param in method.params)
            prior = variants.setdefault((method.name, params), {})
            guard = frozenset(method.bounds) if not method.type_params else frozenset()
            if guard in prior: duplicate_method(class_def, method, params)
            mismatch = prior and method._return_type != next(iter(prior.values()))
            if mismatch: raise Exception(f"{node_info}: Bounded alternatives must agree on the result type.")
            method.variant = len(prior)
            prior[guard] = method._return_type

        return class_def

    def field_decls(self, *decls):
        return list(decls)

    def method_defs(self, *methods):
        meths = []
        forms = {}
        for declaration in methods:
            grouped = isinstance(declaration, list)
            first = declaration[0] if grouped else declaration
            check_accessor_spelling(first, grouped, forms)
            if grouped: meths.extend(declaration)
            else: meths.append(declaration)
        return meths

    def class_region_constraints(self, constraint_list):
        return constraint_list

    def region_part(self, token, is_root=False):
        if is_token_type(token, "FIELD"): return ("self." if is_root else "") + token.value[1:]
        if is_token_type(token, "REGION"): return ("self." if is_root else ".") + token.value
        return ("" if is_root else ".") + token.value

    def region_variable(self, first, *parts):
        return self.region_part(first, True) + "".join(self.region_part(part) for part in parts)

    def resource_binding(self, name, typ, value, body):
        info = NodeInfo(None, self.file_path, self.line_number(name))
        if isinstance(body, WithScope): body = self.block(body)
        return WithScope(info, name.value, typ, value, body)

    def new_scope(self, *statements):
        node_info = NodeInfo(None, self.file_path, statements[0].info.line_number if len(statements) > 0 else 0)
        return NewScope(node_info, list(statements))

    def param_list(self, *params):
        return list(params)

    def no_alias(self, token):
        return self.annotated(Constraints(no_alias=True), token, "no_alias")

    def callable_contract(self, token, constraints):
        if constraints._set or constraints.alias_groups or constraints.no_alias or constraints.all_alias:
            return constraints
        info = NodeInfo(None, self.file_path, self.line_number(token))
        raise SyntaxError(f"Parsing Error: {info}: Empty region contract; write '~> no_alias' instead.")

    def complete_contract(self, constraints):
        return RegionClause(constraints, False)

    def additive_contract(self, token, *terms):
        return RegionClause(self.constraint_list(*terms), True)

    def all_alias(self, token):
        return self.annotated(Constraints(all_alias=True), token, "all_alias")

    def all_alias_constraint(self, token, roots):
        text = "all_alias(" + ", ".join(self.region_name(root) for root in roots) + ")"
        return self.annotated(Constraints(alias_groups=(roots,)), token, text)

    def annotated(self, facts, token, text):
        facts.annotations = (RegionAnnotation(self.line_number(token), facts.copy(), text),)
        return facts

    @staticmethod
    def region_name(name):
        if name.startswith("self.$"): name = name.removeprefix("self.")
        elif name.startswith("self."): name = "@" + name.removeprefix("self.")
        return name.replace(".$", "$")

    def region_relation(self, lhs, op, rhs, token):
        facts = Constraints()
        facts.add((lhs, op, rhs))
        operator = "holds" if op == "<" else op
        text = f"{self.region_name(lhs)} {operator} {self.region_name(rhs)}"
        return self.annotated(facts, token, text)

    def constraint(self, constraints):
        return constraints

    def holds_one(self, lhs, op, rhs):
        return self.region_relation(lhs, "<", rhs, op)

    def holds_many(self, lhs, op, rhs_list):
        return self.constraint_list(*(self.region_relation(lhs, "<", rhs, op) for rhs in rhs_list))

    def many_holds(self, lhs_list, op, rhs):
        return self.constraint_list(*(self.region_relation(lhs, "<", rhs, op) for lhs in lhs_list))

    def equality_chain(self, *items):
        # Lark Token inherits from str, so exclude EQ tokens explicitly.
        region_vars = [item for item in items if isinstance(item, str) and not isinstance(item, Token)]
        operators = [item for item in items if is_token_type(item, "EQ")]
        terms = (self.region_relation(lhs, "==", rhs, op) for lhs, rhs, op in zip(region_vars, region_vars[1:], operators))
        return self.constraint_list(*terms)

    def parenthesized_rv_list(self, rv_list):
        return rv_list

    def region_variable_list(self, *rvs):
        return list(rvs)

    def constraint_list(self, *constraints):
        result = Constraints().union(*constraints)
        result.annotations = tuple(term for constraint in constraints for term in constraint.annotations)
        if not constraints: result.annotations = (RegionAnnotation(0, Constraints(), "{}"),)
        return result

    def alias(self, alias, name, meaning):
        node_info = NodeInfo(None, self.file_path, self.line_number(alias))
        if name.value == "Self": raise Exception(f"Line {self.line_number(alias)}: Alias name Self is reserved.")
        return Alias(node_info, name.value, meaning)

    def import_path(self, prefix, name=None):
        if name is None: return self.qualified_ident(prefix)
        return QualifiedName((*prefix.parts, name.value), prefix.line_number)

    def selection(self, name, alias):
        return ImportSelection(name.value, alias.value if alias else name.value)

    def namespace_alias(self, alias):
        return alias.value

    def import_group(self, *selections):
        return list(selections)

    def import_statement(self, *items):
        return list(items)

    def import_item(self, qualified_name, options):
        node_info = NodeInfo(None, self.file_path, qualified_name.line_number)
        target = resolve_import_target(qualified_name.parts, self.file_path, node_info)
        if isinstance(options, list):
            if not target.opens_namespace(): raise Exception(f"{node_info}: Expected a module before '.{{'.")
            return Import(node_info, qualified_name, target, tuple(options))
        return Import(node_info, qualified_name, target, rename=options)

    def export_statement(self, first_name, *rest_names):
        node_info = NodeInfo(None, self.file_path, first_name.line_number)
        return ExportList(node_info, (first_name, *rest_names))

    def no_export_statement(self, first_name, *rest_names):
        node_info = NodeInfo(None, self.file_path, first_name.line_number)
        return NoExportList(node_info, (first_name, *rest_names))

    def ident_list(self, *ids):
        return list(ids)

    def ident(self, token):
        return token

    def qualified_ident(self, *idents):
        return QualifiedName(tuple(ident.value for ident in idents), self.line_number(idents[0]))

    def param(self, name, typ):
        node_info = NodeInfo(None, self.file_path, self.line_number(name))
        return VarDecl(node_info, name.value, typ)

    def method_param(self, param):
        return param

    def var_decl(self, name, typ, initial_value):
        assignment_info = NodeInfo(None, self.file_path, self.line_number(name))
        cast_info = NodeInfo(None, self.file_path, self.line_number(name))
        ident_info = NodeInfo(None, self.file_path, self.line_number(name))
        nil_info = NodeInfo(None, self.file_path, self.line_number(name))
        if initial_value: return Assignment(assignment_info, Identifier(ident_info, name.value), As(cast_info, initial_value, typ))
        return Assignment(assignment_info, Identifier(ident_info, name.value), As(cast_info, NilLiteral(nil_info), typ))

    def field_decl(self, name, typ):
        node_info = NodeInfo(None, self.file_path, self.line_number(name))
        return FieldDecl(node_info, name.value, typ, None)

    def region_decl(self, name, typ):
        if not is_named_fatptr(typ, "Region"):
            raise Exception(f"Line {self.line_number(name)}: Region variable {name.value} must have type Region.")
        if typ.type_params != NoneAttr() and len(typ.type_params) != 1:
            raise Exception(f"Line {self.line_number(name)}: Region takes one view type.")
        node_info = NodeInfo(None, self.file_path, self.line_number(name))
        return FieldDecl(node_info, name.value, typ, None)

    def assignment(self, target, value):
        node_info = self.chain_info(target)
        if not isinstance(target, (Identifier, MethodCall, TupleLiteral)):
            raise Exception(f"{node_info}: Invalid assignment target.")
        if isinstance(target, MethodCall) and not isinstance(target, Indexation):
            if target.method == "_index": 
                target.method = "_set" + target.method
            else:
                target.method = "_set_" + target.method
            target.arguments = (*target.arguments, value)
            return ExpressionStatement(node_info, target)
        return Assignment(node_info, target, value)

    def if_statement(self, condition, then_block, else_block=None):
        node_info = NodeInfo(None, self.file_path, condition.info.line_number)
        return IfStatement(node_info, condition, then_block, else_block)

    def while_statement(self, condition, body):
        node_info = NodeInfo(None, self.file_path, condition.info.line_number)
        return WhileStatement(node_info, condition, None, body)

    def for_statement(self, inductee, iterable, body):
        line = self.line_number(inductee) if not isinstance(inductee, TupleLiteral) else inductee.info.line_number
        for_info = NodeInfo(None, self.file_path, line)
        inductee_info = NodeInfo(None, self.file_path, line)
        iterator_name = "_iterator_" + random_letters(10)
        iterator_info = NodeInfo(iterator_name, self.file_path, line)
        inductee_name = ("inductee_" + random_letters(10)) if isinstance(inductee, TupleLiteral) else inductee.value
        inductee_id = Identifier(inductee_info, inductee_name)
        iterator_ident = Identifier(iterator_info, iterator_name)
        iterator = MethodCall(iterator_info, iterable, "iterator", [])
        if isinstance(inductee, TupleLiteral):
            destructure_info = NodeInfo(None, self.file_path, line)
            destructure = Assignment(destructure_info, inductee, inductee_id)
            body.statements = [destructure, *body.statements]
        return For(for_info, inductee_id, iterable, iterator, iterator_ident, body)

    def return_statement(self, ret, value):
        node_info = NodeInfo(None, self.file_path, self.line_number(ret))
        return ReturnValue(node_info, value) if value else Return(node_info)

    def break_statement(self, break_token):
        node_info = NodeInfo(None, self.file_path, self.line_number(break_token))
        return Break(node_info)

    def continue_statement(self, continue_token):
        node_info = NodeInfo(None, self.file_path, self.line_number(continue_token))
        return Continue(node_info)

    def compact_statement(self, keyword, name):
        info = NodeInfo(None, self.file_path, self.line_number(keyword))
        return Compact(info, Identifier(info, name.value))

    def typ(self, t):
        return t

    def basic_type(self, type_name):
        type_map = {
            "bool":Bool(),
            "u1":Integer(1, Signedness.UNSIGNED),
            "i1":Integer(1),
            "u8":Integer(8, Signedness.UNSIGNED),
            "i8":Integer(8),
            "u16":Integer(16, Signedness.UNSIGNED),
            "i16":Integer(16),
            "u32":Integer(32, Signedness.UNSIGNED),
            "i32":Integer(32),
            "u64":Integer(64, Signedness.UNSIGNED),
            "i64":Integer(64),
            "u128":Integer(128, Signedness.UNSIGNED),
            "i128":Integer(128),
            "f16":Float(16), "f32":Float(32), "f64":Float(),
            "Any":Any(),
            "Coro":Coro(),
            "Nil":Nil()
        }
        qualified_name = self.qualified_type_name(type_name)
        if qualified_name:
            return self.qualified_basic_type(qualified_name, type_map)
        return resolve_basic_type(type_name, type_map)

    def qualified_basic_type(self, type_name, type_map):
        if len(type_name.parts) == 1:
            name = type_name.parts[0]
            return type_map.get(name, FatPtr.basic(name))
        return make_qualified_type(type_name, self.file_path)

    def union_type(self, left, right):
        return Union.from_list([left, right])

    def nilable_type(self, typ):
        return Union.from_list([typ, Nil()])

    def parameterized_type(self, type_name, types):
        if any(not isinstance(t, TypeAttribute) for t in types):
            offender = next(t for t in types if not isinstance(t, TypeAttribute))
            raise Exception(f"Line {self.line_number(type_name)}: Type parameter {offender} is not a type")
        qualified_name = self.qualified_type_name(type_name)
        type_name_text = qualified_name.parts[-1] if qualified_name else type_name.value
        if type_name_text == "Coroutine":
            return Coroutine([types[0].param_types, types[0].yield_type, types[0].return_type])
        if type_name_text == "Coro":
            if len(types) != 1: raise Exception(f"Line {self.line_number(type_name)}: Coro requires one input type.")
            return Coro(types[0])
        if type_name_text == "Tuple":
            return Tuple.make(types)
        if type_name_text == "Buffer":
            return Buffer([types[0]])
        if qualified_name and len(qualified_name.parts) > 1:
            return make_qualified_type(qualified_name, self.file_path, types)
        return FatPtr.generic(type_name_text, types)

    def function_type(self, type_list, return_type, yield_type, uses, constraints):
        if uses is None: handlers = {name:handler.typ for name, handler in DEFAULT_HANDLERS.items()}
        else: handlers = {param.name:param._type for param in uses}
        if constraints is None: return Function.make(type_list, yield_type or Any(), return_type or Nothing(), handlers)
        roots = [*(f"arg${i}" for i in range(len(type_list)))]
        roots.extend(handlers)
        if return_type: roots.append("ret")
        if handlers: roots.append("cont")
        groups = (*constraints.alias_groups, tuple(roots)) if constraints.all_alias else constraints.alias_groups
        return Function.make(type_list, yield_type or Any(), return_type or Nothing(), handlers, constraints._set, (), groups)

    def type_list(self, *types):
        return types

    def type_count(self, int_tok, typ):
        count = int(int_tok.value, 10 if int_tok.type == "INT" else 0)
        if count > 2**31 - 1:
            raise ValueError("Expected a nonnegative type count fitting in i32.")
        return [typ] * count

    def type_bound(self, ident, bound):
        return Bound(FatPtr.basic(ident.value), bound)

    def type_bound_list(self, *bounds):
        return list(bounds)

    def variance(self, token):
        return 1 if token.value == "+" else -1

    def type_parameter(self, variance, name):
        typ = self.basic_type(name)
        if not isinstance(typ, FatPtr): raise Exception(f"Line {self.line_number(name)}: Cannot use {typ} as a type parameter")
        return TypeParam(name.value, variance or 0)

    def type_parameters(self, *parameters):
        return list(parameters)

    def stackalloc_type(self, inner_type):
        return StackAlloc([inner_type])

    def block(self, *statements):
        node_info = NodeInfo(None, self.file_path, statements[0].info.line_number if len(statements) > 0 else 0)
        return BlockNode(node_info, list(statements))

    def expression(self, expr):
        return expr

    def postfix_target(self, base, *parts):
        current = PostfixChain(base)
        for part in parts[:-1]: current = self.apply_postfix_part(current, part)
        if parts: current = self.apply_target_postfix_part(current, parts[-1])
        return self.finish_target_chain(current)

    def postfix_expr(self, base, *parts):
        current = PostfixChain(base)
        for part in parts:
            current = self.apply_postfix_part(current, part)
        return self.finish_postfix_chain(current)

    def call_suffix(self, args=()):
        return "call", args

    def typed_call_suffix(self, name, types, args):
        return TypedCallSuffix(name.value, tuple(types), args)

    def attr_suffix(self, name):
        return "attr", name.value

    def index_suffix(self, args=()):
        return "index", args

    def apply_postfix_part(self, current, part):
        if isinstance(part, TypedCallSuffix):
            call = self.apply_call_part(self.append_attr(current, part.name), part.args)
            if isinstance(call, PostfixChain): call = call.base
            if not isinstance(call, (MethodCall, DeferredNameAccessCall)): raise Exception("Type arguments require a method call.")
            call.type_args = part.types
            return PostfixChain(call)
        kind, value = part
        if kind == "attr":
            return self.append_attr(current, value)
        if kind == "call":
            return self.apply_call_part(current, value)
        return self.apply_index_part(current, value)

    def apply_target_postfix_part(self, current, part):
        if isinstance(part, TypedCallSuffix): return self.apply_postfix_part(current, part)
        kind, value = part
        if kind == "call":
            return self.apply_target_call_part(current, value)
        return self.apply_postfix_part(current, part)

    def append_attr(self, current, name):
        if isinstance(current, PostfixChain):
            return PostfixChain(current.base, (*current.attrs, name))
        return PostfixChain(current, (name,))

    def apply_call_part(self, current, args):
        if not isinstance(current, PostfixChain):
            raise Exception("Calls should always apply to a postfix chain.")
        if len(current.attrs) == 0:
            return self.call_from_base(current.base, args)
        return self.call_from_attr_chain(current, args)

    def apply_target_call_part(self, current, args):
        if not isinstance(current, PostfixChain):
            raise Exception("Invalid assignment target.")
        if len(current.attrs) == 0:
            raise Exception(f"{self.chain_info(current)}: Invalid assignment target.")
        return self.call_target_from_attr_chain(current, args)

    def call_target_from_attr_chain(self, chain, args):
        info = self.postfix_info(chain, chain.attrs[-1])
        if len(chain.attrs) == 1 and isinstance(chain.base, Identifier):
            return MethodCall(info, chain.base, chain.attrs[0], args)
        if len(chain.attrs) == 1 and isinstance(chain.base, Expression):
            return MethodCall(info, chain.base, chain.attrs[0], args)
        raise Exception(f"{info}: Invalid assignment target.")

    def call_from_base(self, base, args):
        info = self.postfix_info(base, "call")
        if isinstance(base, Identifier):
            return self.bare_function_call(info, base.name, args)
        raise Exception(f"{info}: Cannot call non-function target {base}.")

    def call_from_attr_chain(self, chain, args):
        info = self.postfix_info(chain, chain.attrs[-1])
        if len(chain.attrs) == 1 and isinstance(chain.base, ParametrizedAttribute):
            return self.type_method_call(info, chain.base, chain.attrs[-1], args)
        if len(chain.attrs) == 1 and isinstance(chain.base, QualifiedName):
            return DeferredNameAccessCall(info, chain.base.parts[0], (*chain.base.parts[1:], chain.attrs[0]), args)
        if isinstance(chain.base, Identifier) and chain.base.name == "Intrinsic":
            return self.intrinsic_call(info, chain.attrs[0], args)
        if isinstance(chain.base, Identifier):
            return DeferredNameAccessCall(info, chain.base.name, chain.attrs, args)
        if len(chain.attrs) == 1 and isinstance(chain.base, Expression):
            return MethodCall(info, chain.base, chain.attrs[0], args)
        raise Exception(f"{info}: Unsupported dotted call target {chain}.")

    def apply_index_part(self, current, args):
        if isinstance(current, PostfixChain):
            return self.index_postfix_chain(current, args)
        info = self.postfix_info(current, "index")
        return MethodCall(info, current, "_index", [*args])

    def index_postfix_chain(self, current, args):
        if current.attrs:
            raise Exception(f"{self.chain_info(current)}: Indexed dotted access is not supported.")
        if not isinstance(current.base, Expression):
            raise Exception(f"{self.chain_info(current)}: Indexation target is not an expression.")
        info = self.postfix_info(current, "index")
        return MethodCall(info, current.base, "_index", [*args])

    def finish_postfix_chain(self, current):
        if not isinstance(current, PostfixChain):
            return current
        if current.attrs:
            return self.dotted_value_access(current)
        if isinstance(current.base, (ParametrizedAttribute, QualifiedName)):
            raise Exception(f"{self.chain_info(current)}: Bare type reference is not an expression.")
        return current.base

    def finish_target_chain(self, current):
        if not isinstance(current, PostfixChain):
            return current
        if len(current.attrs) == 0:
            return current.base
        return self.assignment_target_access(current)

    def assignment_target_access(self, current):
        if len(current.attrs) != 1:
            raise Exception(f"{self.chain_info(current)}: Invalid assignment target.")
        if not isinstance(current.base, Expression):
            raise Exception(f"{self.chain_info(current)}: Invalid assignment target.")
        info = self.postfix_info(current, current.attrs[0])
        return MethodCall(info, current.base, current.attrs[0], [])

    def dotted_value_access(self, current):
        if isinstance(current.base, Identifier):
            return DeferredNameAccessValue(self.chain_info(current), current.base.name, current.attrs)
        raise Exception(f"{self.chain_info(current)}: Standalone dotted access is not supported.")

    def chain_info(self, current):
        base = current.base if isinstance(current, PostfixChain) else current
        if isinstance(base, Node):
            return base.info
        if isinstance(base, QualifiedName):
            return NodeInfo(None, self.file_path, base.line_number)
        return NodeInfo(None, self.file_path, 0)

    def postfix_info(self, current, name):
        info = self.chain_info(current)
        return NodeInfo(None, info.filepath, info.line_number)

    def comparison_single(self, arithmetic):
        return arithmetic

    def arithmetic_single(self, term):
        return term

    def arithmetic(self, left, op, right):
        node_info = NodeInfo(None, self.file_path, self.line_number(op))
        return BinaryOp(node_info, left, OPERATORS[op.value], right)

    comparison = arithmetic

    def logical(self, left, op, right):
        node_info = NodeInfo(None, self.file_path, self.line_number(op))
        return Logical(node_info, left, op.value, right)

    def is_check(self, lhs, op, typ):
        node_info = NodeInfo(None, self.file_path, lhs.info.line_number)
        return TypeCheck(node_info, lhs, typ)

    def isnot_check(self, lhs, op, neg, typ):
        node_info = NodeInfo(None, self.file_path, lhs.info.line_number)
        return NegatedTypeCheck(node_info, lhs, typ)

    def term_single(self, cast):
        return cast

    def factor_single(self, primary):
        return primary

    def logical_single(self, comparison):
        return comparison

    def cast_single(self, factor):
        return factor

    def neg_op(self, minus, expr):
        if isinstance(expr, IntegerLiteral) and expr.signed:
            node_info = NodeInfo(None, self.file_path, expr.info.line_number)
            return IntegerLiteral(node_info, -1 * expr.value, 32)
        node_info = NodeInfo(None, self.file_path, self.line_number(minus))
        return NegativeOp(node_info, expr)

    def not_op(self, exclam, expr):
        node_info = NodeInfo(None, self.file_path, self.line_number(exclam))
        return Not(node_info, expr)

    def as_op(self, operand, astoken, typ):
        node_info = NodeInfo(None, self.file_path, self.line_number(astoken))
        return As(node_info, operand, typ, force=True);

    def into_op(self, operand, astoken, typ):
        node_info = NodeInfo(None, self.file_path, self.line_number(astoken))
        return Into(node_info, operand, typ);

    def splat(self, lanes, oftoken, value):
        node_info = NodeInfo(None, self.file_path, self.line_number(oftoken))
        return Splat(node_info, lanes, value);

    def ramp(self, lanes, fromtoken, value):
        node_info = NodeInfo(None, self.file_path, self.line_number(fromtoken))
        return Ramp(node_info, lanes, value);

    def paren_expr(self, expr):
        return expr

    def expression_list(self, *expressions):
        return expressions

    def int_literal(self, token):
        node_info = NodeInfo(None, self.file_path, self.line_number(token))
        value = int(token.value.replace("_",""))
        return IntegerLiteral(node_info, value, 32)

    def unsigned_literal(self, token):
        node_info = NodeInfo(None, self.file_path, self.line_number(token))
        return IntegerLiteral(node_info, int(token.value, 0), 32, signed=False)

    def float_literal(self, token):
        node_info = NodeInfo(None, self.file_path, self.line_number(token))
        return DoubleLiteral(node_info, float(token.value.replace("_","")))

    def string_text(self, token):
        value = ast.literal_eval(f"\"{token.value}\"")
        node_info = NodeInfo(None, self.file_path, self.line_number(token))
        return StringLiteral(node_info, value)

    def escaped_interp_open(self, token):
        node_info = NodeInfo(None, self.file_path, self.line_number(token))
        return StringLiteral(node_info, "${")

    def string_interp(self, interp_open, expr):
        return expr

    def string_literal(self, open_quote, *parts_and_close):
        close_quote = parts_and_close[-1]
        string_parts = parts_and_close[:-1]
        node_info = NodeInfo(None, self.file_path, self.line_number(open_quote))
        if all(isinstance(part, StringLiteral) for part in string_parts):
            concatenated = "".join([literal.value for literal in string_parts])
            return StringLiteral(node_info, concatenated)
        return InterpolatedStringLiteral(node_info, string_parts)

    def char_literal(self, token):
        node_info = NodeInfo(None, self.file_path, self.line_number(token))
        return CharLiteral(node_info, ast.literal_eval(token.value))

    def array_literal(self, lbracket, elems, elem_type):
        node_info = NodeInfo(None, self.file_path, self.line_number(lbracket))
        return ArrayLiteral(node_info, tuple(elems), elem_type)

    def kv_pair(self, key, value):
        return (key, value)

    def dictionary_literal(self, lbrace, kv_1, *kv_rest):
        all_pairs = [kv_1, *kv_rest]
        node_info = NodeInfo(None, self.file_path, self.line_number(lbrace))
        return DictionaryLiteral(node_info, all_pairs)

    def tuple_literal(self, first, second, *rest):
        node_info = NodeInfo(None, self.file_path, first.info.line_number)
        return TupleLiteral(node_info, (first, second, *rest))

    def function_literal(self, param_list, yield_type, uses, arrow, block):
        anon_name = "_functionliteral_" + random_letters(10)
        node_info = NodeInfo(None, self.file_path, self.line_number(arrow))
        return FunctionLiteral(node_info, anon_name, tuple(param_list), block, yield_type or DEFAULT_YIELD_TYPE, uses)

    def inclusive_range_literal(self, start, end):
        node_info = NodeInfo(None, self.file_path, start.info.line_number)
        return InclusiveRangeLiteral(node_info, start, end)

    def exclusive_range_literal(self, start, end):
        node_info = NodeInfo(None, self.file_path, start.info.line_number)
        return ExclusiveRangeLiteral(node_info, start, end)

    def bool_literal(self, token):
        intval = {"true":1,"false":0}[token.value]
        node_info = NodeInfo(None, self.file_path, self.line_number(token))
        return BoolLiteral(node_info, intval)

    def nil_literal(self, token):
        node_info = NodeInfo(None, self.file_path, self.line_number(token))
        return NilLiteral(node_info)

    def primary(self, literal):
        return literal

    def primary_atom(self, value):
        return self.qualified_type_name(value) or value

    def qualified_type_name(self, value):
        if isinstance(value, QualifiedName):
            return value
        if not is_token_type(value, "QUALIFIED_TYPE"):
            return None
        return QualifiedName(tuple(value.value.split(".")), self.line_number(value))

    def identifier(self, token):
        node_info = NodeInfo(None, self.file_path, self.line_number(token))
        return Identifier(node_info, token.value)

    def sizeof_call(self, typ):
        node_info = NodeInfo(None, self.file_path, 0)
        return SizeOfCall(node_info, typ)

    def object_creation(self, receiver, lbrace, *args):
        node_info = NodeInfo(None, self.file_path, self.line_number(lbrace))
        if isinstance(receiver, QualifiedType):
            return self.construct_type(node_info, receiver, args)
        qualified_name = self.qualified_type_name(receiver)
        if qualified_name:
            receiver_type = make_qualified_type(qualified_name, self.file_path)
            return self.construct_type(node_info, receiver_type, args)
        if isinstance(receiver, Identifier) and receiver.name[0].isupper():
            if receiver.name == "Coroutine":
                return CoCreate(node_info, "coroutine_" + random_letters(10), args)
            if receiver.name == "Coro": return CoroCreation(node_info, args)
            return ObjectCreation(node_info, random_letters(10), FatPtr.basic(receiver.name), args)
        if isinstance(receiver, ParametrizedAttribute):
            return self.construct_type(node_info, receiver, args)
        if receiver.value == "Coroutine":
            return CoCreate(node_info, "coroutine_" + random_letters(10), args)
        if receiver.value == "Coro": return CoroCreation(node_info, args)
        return ObjectCreation(node_info, random_letters(10), FatPtr.basic(receiver.value), args)

    def type_method_call(self, node_info, receiver_type, method_name, args):
        if isinstance(receiver_type, Buffer) and method_name == "new":
            raise Exception(f"{node_info}: Use Buffer[T]{{size}} to allocate a buffer.")
        if isinstance(receiver_type, FatPtr) and receiver_type.cls.data == "Coroutine" and method_name == "new":
            return CoCreate(node_info, "coroutine_" + random_letters(10), args)
        if isinstance(receiver_type, Coro) and method_name == "new": return CoroCreation(node_info, args, receiver_type)
        if method_name == "new":
            return ObjectCreation(node_info, random_letters(10), receiver_type, args)
        return ClassMethodCall(node_info, receiver_type, method_name, args)

    def intrinsic_call(self, node_info, method_name, args):
        return IntrinsicCall(node_info, "Intrinsic", method_name, args)

    def bare_function_call(self, node_info, function_name, args):
        if function_name == "print":
            return PrintCall(node_info, args)
        if function_name == "printf":
            return PrintFCall(node_info, args)
        if function_name == "cttz":
            return CttzCall(node_info, args)
        if function_name == "blsr":
            return BlsrCall(node_info, args)
        return FunctionCall(node_info, function_name, args)

    def construct_type(self, node_info, receiver_type, args):
        if isinstance(receiver_type, Buffer):
            return ObjectCreation(node_info, random_letters(10), receiver_type, args)
        return self.type_method_call(node_info, receiver_type, "new", args)

    def yield_call(self, word, expression):
        node_info = NodeInfo(None, self.file_path, self.line_number(word))
        return CoYield(node_info, expression)

    def expression_statement(self, expression):
        node_info = NodeInfo(None, self.file_path, expression.info.line_number)
        return ExpressionStatement(node_info, expression)

