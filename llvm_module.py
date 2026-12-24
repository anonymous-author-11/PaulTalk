"""Prepare a dogfooded development module while LLVM owns its IR."""

import ctypes as c
from dataclasses import dataclass
from functools import cache
from itertools import chain
import os
import subprocess

from mlir_api import library


@dataclass
class FrameRoutines:
    names: list[bytes]
    bitcode: bytes


class LLVM:
    def __init__(self):
        api = library()
        bind = api.bind
        ptr, string = c.c_void_p, c.c_char_p
        output = c.POINTER(ptr)
        self.context = bind("LLVMGetModuleContext", ptr, ptr)
        self.buffer = bind("LLVMCreateMemoryBufferWithMemoryRangeCopy", ptr, string, c.c_size_t, string)
        self.parse = bind("LLVMParseIRInContext", c.c_int, ptr, ptr, output, output)
        self.link = bind("LLVMLinkModules2", c.c_int, ptr, ptr)
        self.options = bind("LLVMCreatePassBuilderOptions", ptr)
        self.dispose_options = bind("LLVMDisposePassBuilderOptions", None, ptr)
        self.run = bind("LLVMRunPasses", ptr, ptr, string, ptr, ptr)
        self.error_message = bind("LLVMGetErrorMessage", ptr, ptr)
        self.dispose_error = bind("LLVMDisposeErrorMessage", None, ptr)
        self.dispose_message = api.llvm_message_destroy
        self.hoist = bind("ptalkHoistAllocas", None, ptr)
        self.write = bind("LLVMWriteBitcodeToFile", c.c_int, ptr, string)
        self.triple = bind("LLVMSetTarget", None, ptr, string)
        self.layout = bind("LLVMSetDataLayout", None, ptr, string)
        self.function = bind("LLVMGetNamedFunction", ptr, ptr, string)
        self.attribute = bind("LLVMGetEnumAttributeKindForName", c.c_uint, string, c.c_size_t)
        self.enum_attribute = bind("LLVMCreateEnumAttribute", ptr, ptr, c.c_uint, c.c_uint64)
        self.string_attribute = bind("LLVMCreateStringAttribute", ptr, ptr, string, c.c_uint, string, c.c_uint)
        self.add_attribute = bind("LLVMAddAttributeAtIndex", None, ptr, c.c_uint, ptr)
        self.remove_attribute = bind("LLVMRemoveEnumAttributeAtIndex", None, ptr, c.c_uint, c.c_uint)
        self.linkage = bind("LLVMSetLinkage", None, ptr, c.c_int)
        self.visibility = bind("LLVMSetVisibility", None, ptr, c.c_int)
        self.first_global = bind("LLVMGetFirstGlobal", ptr, ptr)
        self.next_global = bind("LLVMGetNextGlobal", ptr, ptr)
        self.first_function = bind("LLVMGetFirstFunction", ptr, ptr)
        self.next_function = bind("LLVMGetNextFunction", ptr, ptr)
        self.get_linkage = bind("LLVMGetLinkage", c.c_int, ptr)
        self.is_declaration = bind("LLVMIsDeclaration", c.c_int, ptr)
        self.name = bind("LLVMGetValueName2", string, ptr, c.POINTER(c.c_size_t))
        self.comdat = bind("LLVMGetComdat", ptr, ptr)
        self.group = bind("LLVMGetOrInsertComdat", ptr, ptr, string)
        self.set_group = bind("LLVMSetComdat", None, ptr, ptr)
        self.first_use = bind("LLVMGetFirstUse", ptr, ptr)
        self.next_use = bind("LLVMGetNextUse", ptr, ptr)
        self.user = bind("LLVMGetUser", ptr, ptr)
        self.block = bind("LLVMGetInstructionParent", ptr, ptr)
        self.parent = bind("LLVMGetBasicBlockParent", ptr, ptr)
        self.has_attribute = bind("LLVMGetEnumAttributeAtIndex", ptr, ptr, c.c_uint, c.c_uint)
        self.initialize = bind("ptalkInitializeNativeTarget", c.c_bool)
        self.flags = bind("LLVMParseCommandLineOptions", None, c.c_int, c.POINTER(string), string)
        self.target = bind("LLVMGetTargetFromTriple", c.c_int, string, output, output)
        self.machine = bind("LLVMCreateTargetMachine", ptr, ptr, string, string, string, c.c_int, c.c_int, c.c_int)
        self.dispose_machine = bind("LLVMDisposeTargetMachine", None, ptr)
        self.emit = bind("LLVMTargetMachineEmitToFile", c.c_int, ptr, ptr, string, c.c_int, output)

    def failure(self, message):
        try: raise ValueError(c.string_at(message).decode())
        finally: self.dispose_message(message)

    def read(self, context, data):
        other, error = c.c_void_p(), c.c_void_p()
        buffer = self.buffer(data, len(data), b"runtime")
        if self.parse(context, buffer, c.byref(other), c.byref(error)): self.failure(error)
        return other

    def link_ir(self, module, data, imports=()):
        other = self.read(self.context(module), data)
        for name in imports: self.linkage(self.function(other, name), 1)  # LLVMAvailableExternallyLinkage
        if self.link(module, other): raise ValueError("Could not link runtime bitcode")

    def frame_users(self, module):
        # After mandatory inlining these primitives identify routines that inspect
        # their caller's native frame or save a return address into that frame.
        inline = self.attribute(b"alwaysinline", 12)
        names = set()
        for name in (b"llvm.eh.sjlj.setjmp", b"llvm.localaddress", b"llvm.addressofreturnaddress.p0", b"llvm.stacksave.p0"):
            primitive = self.function(module, name)
            if not primitive: continue
            calls = values(self.first_use(primitive), self.next_use)
            callers = (self.parent(self.block(self.user(use))) for use in calls)
            names.update(self.symbol(fn) for fn in callers if self.get_linkage(fn) == 0 and self.has_attribute(fn, -1, inline))
        return sorted(names)

    def symbol(self, value):
        return self.name(value, c.byref(c.c_size_t()))

    @cache
    def frames(self, source, opt, extract):
        passes = "-passes=always-inline,function(sroa,early-cse,simplifycfg),globaldce"
        flat = subprocess.check_output([opt, passes, "-", "-o", "-"], input=source)
        api = library()
        context = api.llvm_context_create()
        try:
            module = self.read(context, flat)
            try: names = self.frame_users(module)
            finally: api.llvm_module_destroy(module)
        finally: api.llvm_context_destroy(context)
        selected = ["--func=" + n.decode() for n in names]
        bitcode = subprocess.check_output([extract, *selected, "-", "-o", "-"], input=flat)
        return FrameRoutines(names, bitcode)

    def prepare(self, module, wrappers, layout, frames):
        self.link_ir(module, wrappers)
        declared = (self.function(module, name) for name in frames.names)
        if any(fn and self.first_use(fn) for fn in declared):
            self.link_ir(module, frames.bitcode, frames.names)
        else: self.link_ir(module, layout)
        # Development objects share dynamic view and field lookups across callers.
        for name in (b"get_offset", b"field_entry"):
            fn = self.function(module, name)
            if fn and not self.is_declaration(fn): self.share(fn)
        options = self.options()
        passes = b"always-inline,function(sroa,early-cse,simplifycfg,instcombine<max-iterations=2>),globaldce,verify"
        try: error = self.run(module, passes, None, options)
        finally: self.dispose_options(options)
        if error:
            message = self.error_message(error)
            try: raise ValueError(c.string_at(message).decode())
            finally: self.dispose_error(message)
        self.hoist(module)
        checkpoint = self.function(module, b"llvm.eh.sjlj.setjmp")
        if not checkpoint: return
        attr = self.string_attribute(self.context(module), b"frame-pointer", 13, b"all", 3)
        for use in values(self.first_use(checkpoint), self.next_use):
            self.add_attribute(self.parent(self.block(self.user(use))), -1, attr)

    def share(self, fn):
        self.linkage(fn, 3)  # LLVMLinkOnceODRLinkage
        self.visibility(fn, 1)  # LLVMHiddenVisibility
        self.remove_attribute(fn, -1, self.attribute(b"alwaysinline", 12))

    def inline_single_calls(self, module):
        if not self.function(module, b"__pt_call"): return
        attr = self.enum_attribute(self.context(module), self.attribute(b"alwaysinline", 12), 0)
        for fn in values(self.first_function(module), self.next_function):
            if self.get_linkage(fn) != 8 or not self.symbol(fn).startswith(b"__pt_call"): continue
            use = self.first_use(fn)
            if use and not self.next_use(use): self.add_attribute(fn, -1, attr)

    def save(self, module, path):
        if self.write(module, os.fsencode(path)): raise OSError(f"Could not write {path}")

    def coff_groups(self, module):
        # COFF uses a COMDAT to coalesce separately emitted definitions.
        length = c.c_size_t()
        globals_ = values(self.first_global(module), self.next_global)
        functions = values(self.first_function(module), self.next_function)
        for value in chain(globals_, functions):
            if self.get_linkage(value) not in (3, 6) or self.is_declaration(value) or self.comdat(value): continue
            self.set_group(value, self.group(module, self.name(value, c.byref(length))))

    @cache
    def codegen(self, flags):
        if not self.initialize(): raise ValueError("LLVM could not initialize the native target")
        args = [b"paultalk", *(s.encode() for s in flags if not s.startswith("-O="))]
        self.flags(len(args), (c.c_char_p * len(args))(*args), None)

    def object(self, module, path, triple, flags):
        self.codegen(flags)
        target, error = c.c_void_p(), c.c_void_p()
        if self.target(triple, c.byref(target), c.byref(error)): self.failure(error)
        machine = self.machine(target, triple, b"", b"", 0, 0, 0)
        if not machine: raise ValueError(f"Could not create target machine for {triple.decode()}")
        try:
            if self.emit(machine, module, os.fsencode(path), 1, c.byref(error)): self.failure(error)
        finally: self.dispose_machine(machine)


@cache
def llvm(): return LLVM()


def values(first, advance):
    while first:
        yield first
        first = advance(first)
