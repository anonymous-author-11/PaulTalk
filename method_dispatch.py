from dataclasses import dataclass
from typing import Dict, Set, List, Optional, FrozenSet, Tuple, Sequence
from enum import Enum
from xdsl.ir import TypeAttribute
from utils import *
from scope import Scope
import functools
from itertools import chain
from hi import FatPtr

def types_overlap(env, left, right):
    return env.subtype(left, right) or env.subtype(right, left) or not disjoint_types(env, left, right)

def disjoint_types(env, left, right):
    left = env.bound(left)
    right = env.bound(right)
    if env.subtype(left, right) or env.subtype(right, left): return False
    if isinstance(left, Union): return all(disjoint_types(env, typ, right) for typ in left.types.data)
    if isinstance(right, Union): return all(disjoint_types(env, left, typ) for typ in right.types.data)
    if isinstance(left, Intersection): return any(disjoint_types(env, typ, right) for typ in left.types.data)
    if isinstance(right, Intersection): return any(disjoint_types(env, left, typ) for typ in right.types.data)
    return is_builtin(left) or is_builtin(right) or not ClassMock([left, right]).c3_linearization_possible(env)

@dataclass(frozen=True)
class DispatchBlock:
    name: str

@dataclass(frozen=True)
class FinalBlock(DispatchBlock):
    associated_method: "Method"

    def __repr__(self):
        return f"block {self.name}: goto method {self.associated_method}"

@dataclass(frozen=True)
class TestBlock(DispatchBlock):
    first_succ_name: DispatchBlock
    second_succ_name: DispatchBlock
    typ: TypeAttribute
    arg_position: int

    @classmethod
    def expand(cls, name, success, failure, typ, position):
        if isinstance(typ, Intersection):
            names = [name, *(random_letters(10) for _ in typ.types.data[1:]), success]
            blocks = (cls.expand(names[i], names[i + 1], failure, member, position) for i, member in enumerate(typ.types))
            return list(chain.from_iterable(blocks))
        if not isinstance(typ, Union): return [cls(name, success, failure, typ, position)]
        # Test nil before class RTTI, since a nil value can have a null vptr.
        members = sorted(typ.types.data, key=lambda member: member != Nil())
        names = [name, *(random_letters(10) for _ in members[1:]), failure]
        blocks = (cls.expand(names[i], success, names[i + 1], member, position) for i, member in enumerate(members))
        return [*chain.from_iterable(blocks)]

    @classmethod
    def sequence(cls, name, success, failure, types, position):
        names = [name, *(random_letters(10) for _ in types[1:]), success]
        checks = enumerate(types)
        blocks = (cls.expand(names[i], names[i + 1], failure, typ, position + i) for i, typ in checks)
        return list(chain.from_iterable(blocks))

    def __repr__(self):
        return f"block {self.name}: if subtype of {self.typ} goto block {self.first_succ_name} else goto {self.second_succ_name}"

@dataclass(frozen=True)
class Transition:
    """A transition to a target state guarded by a predicate"""

    # Type that the runtime type must be a subtype of
    name: str
    primary_type: TypeAttribute
    # A competing method excludes this transition only if all its remaining arguments match.
    exclusions: list[tuple[TypeAttribute, ...]]
    success_state: "State"
    arg_position: int

    def __repr__(self) -> str:
        req = str(self.primary_type)
        forb = ", ".join(str(signature) for signature in self.exclusions)
        return f"<: {{{req}}} ∉ {{{forb}}}"

    def blocks(self, next_transition_name=None) -> Sequence[DispatchBlock]:

        success = self.success_state.id
        failure = next_transition_name if next_transition_name else success

        if not self.exclusions:
            return TestBlock.expand(self.name, success, failure, self.primary_type, self.arg_position)

        names = [*[random_letters(10) for _ in self.exclusions], success]
        first = TestBlock.expand(self.name, names[0], failure, self.primary_type, self.arg_position)
        checks = enumerate(self.exclusions)
        rest = (TestBlock.sequence(names[i], failure, names[i + 1], types, self.arg_position) for i, types in checks)
        return [*first, *chain.from_iterable(rest)]

@dataclass(frozen=True)
class State:
    """A state in the automaton"""
    id: str
    # Position in the argument list we're dispatching on
    arg_position: int
    # Methods that could still be applicable
    active_methods: FrozenSet["Method"]
    # Transitions to other states
    transitions: List[Transition]
    # Method to dispatch to if this is a final state
    final_method: Optional["Method"]
    
    def __repr__(self) -> str:
        parts = [f"State {self.id} (pos {self.arg_position})"]
        if self.final_method:
            parts.append(f"final: {self.final_method}")
        if self.transitions:
            parts.append("transitions:")
            for t in self.transitions:
                parts.append(f"  {t} → {t.target_state_id}")
        return "\n".join(parts)

    def blocks(self) -> Sequence[DispatchBlock]:
        if self.final_method:
            return [FinalBlock(self.id, self.final_method)]
        ary = [*[trans.name for trans in self.transitions], None]
        return [*chain.from_iterable(trans.blocks(ary[i + 1]) for i, trans in enumerate(self.transitions))]

class Automaton:
    """Multiple dispatch automaton"""
    def __init__(self, 
                 states: Dict[str, State],
                 initial_state_id: str):
        """
        Initialize an automaton.
        
        Args:
            states: Map of state IDs to states
            initial_state_id: ID of the initial state
        """
        self._states = states
        self._initial_state_id = initial_state_id
        
    @property
    def initial_state(self) -> State:
        return self._states[self._initial_state_id]
    
    def get_state(self, state_id: str) -> State:
        return self._states[state_id]

    @classmethod
    def build(cls, methods: Set["Method"], scope) -> 'Automaton':
        """
        Construct an automaton from a set of methods.
        
        Args:
            methods: Set of methods to dispatch between
            scope: Contains the type environment
        """
        builder = _AutomatonBuilder(methods, scope)
        return builder.build()

class _AutomatonBuilder:
    """Helper class for constructing an automaton"""
    
    def __init__(self, methods: Set["Method"], scope: Scope):
        self._methods = methods
        self.scope = scope
        self._parameters = {method: [self.dispatch_type(method, typ) for typ in method.param_types()] for method in methods}
        self._states: Dict[str, State] = {}
        # Cache of (methods, position) -> state_id
        self._state_cache: Dict[Tuple[FrozenSet["Method"], int], str] = {}

    def dispatch_type(self, method, typ):
        # The automaton's class scope does not contain method-local bounds.
        bound = method.type_env.bound(typ)
        return typ if bound == self.scope.type_env.bound(typ) else bound
        
    def build(self) -> Automaton:
        """Build the automaton"""
        # Create initial state with all methods
        initial_state = self._get_or_create_state(frozenset(self._methods), 0)
        return Automaton(self._states, initial_state.id)
    
    def _get_or_create_state(self, 
                            active_methods: FrozenSet["Method"], 
                            arg_position: int) -> str:
        """Get existing state or create new one"""
        cache_key = (active_methods, arg_position)
        if cache_key in self._state_cache:
            return self._state_cache[cache_key]
        
        # Create new state
        state_id = random_letters(10)
        self._state_cache[cache_key] = state_id
        
        # If we've processed all arguments and have one method, it's final
        if active_methods and arg_position >= len(next(iter(active_methods)).param_types()):
            if not len(active_methods) == 1: 
                raise Exception(f"Ambiguous dispatch! {len(active_methods)} left at arg_position {arg_position}")
            self._states[state_id] = State(
                id=state_id,
                arg_position=arg_position,
                active_methods=active_methods,
                transitions=(),
                final_method=next(iter(active_methods))
            )
            return self._states[state_id]
        
        # Build transitions for this state
        transitions = self._build_transitions(active_methods, arg_position, state_id)
        
        self._states[state_id] = State(
            id=state_id,
            arg_position=arg_position,
            active_methods=active_methods,
            transitions=tuple(transitions),
            final_method=None
        )
        return self._states[state_id]
    
    def _build_transitions(self,
                          active_methods: FrozenSet["Method"],
                          arg_position: int,
                          state_id: str) -> List[Transition]:
        """Build transitions with disjoint predicates"""
        if not active_methods:
            return []
            
        # Group methods by their required supertypes at this position
        methods_by_type: Dict[TypeAttribute, Set["Method"]] = {}
        for method in active_methods:
            if arg_position >= len(self._parameters[method]): continue
            param_type = self._parameters[method][arg_position]
            methods_by_type.setdefault(param_type, set()).add(method)

        def cmp_key1(a, b): return -1 if isinstance(b[0], FatPtr) and not isinstance(a[0], FatPtr) else 0
        def cmp_key2(a, b): return -1 if self.scope.subtype(a[0], b[0]) else 0
        sorted_methods_by_type = sorted(methods_by_type.items(), key=functools.cmp_to_key(cmp_key1))
        sorted_methods_by_type = sorted(sorted_methods_by_type, key=functools.cmp_to_key(cmp_key2))
        
        transitions = []
        # Partially order by subtyping relation, then process each method group independently
        names = [random_letters(10) for k in methods_by_type]
        names[0] = state_id
        for (i, (primary_type, methods)) in enumerate(sorted_methods_by_type):
            excluded = self._exclusions(primary_type, methods_by_type, arg_position)
            
            success_state = self._get_or_create_state(
                frozenset(methods),
                arg_position + 1
            )
            
            guard = self.scope.type_env.bound(primary_type)
            transitions.append(Transition(names[i], guard, excluded, success_state, arg_position))
            
        return transitions
    
    def _exclusions(self, primary, groups, position):
        others = (typ for typ in groups if typ != primary and not self.scope.subtype(primary, typ))
        overlapping = (typ for typ in others if not disjoint_types(self.scope.type_env, typ, primary))
        methods = chain.from_iterable(groups[typ] for typ in overlapping)
        signatures = (self._parameters[method][position:] for method in methods)
        required = [self._parameters[method][position:] for method in groups[primary]]
        guards = list(dict.fromkeys(tuple(self._guard(signature, required)) for signature in signatures))
        return self._minimize_exclusions(guards)

    def _guard(self, signature, required):
        end = len(signature)
        # Shared trailing requirements cannot distinguish these candidates.
        while end > 1 and all(self.scope.subtype(params[end - 1], signature[end - 1]) for params in required):
            end -= 1
        return [self.scope.type_env.bound(typ) for typ in signature[:end]]

    def _minimize_exclusions(self, guards):
        def compare(left, right): return -1 if self.scope.subtype(left[0], right[0]) else 0
        minimal = []
        for guard in sorted(guards, key=functools.cmp_to_key(compare)):
            # Preserve the existing exclusion ordering only when the tails agree.
            covered = any(other[1:] == guard[1:] and self.scope.subtype(other[0], guard[0]) for other in minimal)
            if not covered: minimal.append(guard)
        return minimal

@dataclass
class ClassMock:

    direct_supertypes: List[TypeAttribute]

    def c3_linearization_possible(self, scope) -> bool:

        def merge(seqs):
            result = []
            while True:
                nonempty = [seq for seq in seqs if seq]
                if not nonempty:
                    return result
                for seq in nonempty:
                    candidate = seq[0]
                    if not any(candidate in s[1:] for s in nonempty):
                        result.append(candidate)
                        for s in nonempty:
                            if s[0] == candidate:
                                del s[0]
                        break
                else:
                    return False
        
        linearizations = [scope.get_class(None, sup).c3_linearization(sup.type_params.data if sup.type_params != NoneAttr() else []) for sup in self.direct_supertypes]
        linearizations.append(self.direct_supertypes)
        
        order = merge(linearizations)
        return True
