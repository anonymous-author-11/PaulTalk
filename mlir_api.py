import ctypes as c
from contextlib import contextmanager
from functools import cache
from pathlib import Path
import sys


class Handle(c.Structure):
    _fields_ = [("ptr", c.c_void_p)]


class StringRef(c.Structure):
    _fields_ = [("data", c.c_void_p), ("length", c.c_ssize_t)]


class Result(c.Structure):
    _fields_ = [("value", c.c_byte)]


Callback = c.CFUNCTYPE(None, StringRef, c.c_void_p)


def ref(value): return StringRef(c.cast(c.c_char_p(value), c.c_void_p), len(value))

def library_path() -> Path:
    names = {"win32":"ptalk_mlir.dll", "linux":"libptalk_mlir.so", "darwin":"libptalk_mlir.dylib"}
    return Path(__file__).resolve().parent / "executables" / names[sys.platform]


class Library:
    def __init__(self):
        path = library_path()
        if not path.is_file():
            raise FileNotFoundError(f"Missing MLIR library: {path}. Build it with cmake --build standalone/build --target ptalk_mlir")
        self.dll = c.CDLL(str(path))
        self.context_create = self.bind("mlirContextCreate", Handle)
        self.context_destroy = self.bind("mlirContextDestroy", None, Handle)
        self.unregistered = self.bind("mlirContextSetAllowUnregisteredDialects", None, Handle, c.c_bool)
        self.registry_create = self.bind("mlirDialectRegistryCreate", Handle)
        self.registry_destroy = self.bind("mlirDialectRegistryDestroy", None, Handle)
        self.register_dialects = self.bind("mlirRegisterAllDialects", None, Handle)
        self.append_registry = self.bind("mlirContextAppendDialectRegistry", None, Handle, Handle)
        self.register_translations = self.bind("mlirRegisterAllLLVMTranslations", None, Handle)
        self.register_passes = self.bind("mlirRegisterAllPasses", None)
        self.register_custom = self.bind("ptalkRegisterPasses", None)
        self.location_get = self.bind("mlirLocationUnknownGet", Handle, Handle)
        self.module_create = self.bind("mlirModuleCreateEmpty", Handle, Handle)
        self.module_parse = self.bind("mlirModuleCreateParse", Handle, Handle, StringRef)
        self.module_op = self.bind("mlirModuleGetOperation", Handle, Handle)
        self.module_body = self.bind("mlirModuleGetBody", Handle, Handle)
        self.module_destroy = self.bind("mlirModuleDestroy", None, Handle)
        self.append = self.bind("mlirBlockAppendOwnedOperation", None, Handle, Handle)
        self.detach = self.bind("mlirOperationRemoveFromParent", None, Handle)
        self.block_first = self.bind("mlirBlockGetFirstOperation", Handle, Handle)
        self.op_next = self.bind("mlirOperationGetNextInBlock", Handle, Handle)
        self.op_attr = self.bind("mlirOperationGetAttributeByName", Handle, Handle, StringRef)
        self.set_attr = self.bind("mlirOperationSetAttributeByName", None, Handle, StringRef, Handle)
        self.remove_attr = self.bind("mlirOperationRemoveAttributeByName", c.c_bool, Handle, StringRef)
        self.attr_parse = self.bind("mlirAttributeParseGet", Handle, Handle, StringRef)
        self.rename = self.bind("ptalkRename", None, Handle, Handle)
        self.pm_create = self.bind("mlirPassManagerCreate", Handle, Handle)
        self.pm_destroy = self.bind("mlirPassManagerDestroy", None, Handle)
        self.pm_inner = self.bind("mlirPassManagerGetAsOpPassManager", Handle, Handle)
        self.parse_pipeline = self.bind("mlirParsePassPipeline", Result, Handle, StringRef, Callback, c.c_void_p)
        self.run_passes = self.bind("mlirPassManagerRunOnOp", Result, Handle, Handle)
        self.verify_passes = self.bind("mlirPassManagerEnableVerifier", None, Handle, c.c_bool)
        self.verify = self.bind("mlirOperationVerify", c.c_bool, Handle)
        self.llvm_context_create = self.bind("LLVMContextCreate", c.c_void_p)
        self.llvm_context_destroy = self.bind("LLVMContextDispose", None, c.c_void_p)
        self.llvm_translate = self.bind("mlirTranslateModuleToLLVMIR", c.c_void_p, Handle, c.c_void_p)
        self.llvm_print = self.bind("LLVMPrintModuleToString", c.c_void_p, c.c_void_p)
        self.llvm_message_destroy = self.bind("LLVMDisposeMessage", None, c.c_void_p)
        self.llvm_module_destroy = self.bind("LLVMDisposeModule", None, c.c_void_p)
        self.parse = self.bind("ptalkParse", Handle, Handle, StringRef)
        self.print = self.bind("ptalkPrint", None, Handle, Callback, c.c_void_p)
        self.compile_patterns = self.bind("ptalkCompilePatterns", c.c_void_p, Handle, Handle)
        self.lower = self.bind("ptalkLower", None, Handle, c.c_void_p)
        self.destroy_patterns = self.bind("ptalkDestroyPatterns", None, c.c_void_p)
        self.register_passes()
        self.register_custom()

    def bind(self, name, result, *arguments):
        function = getattr(self.dll, name)
        function.restype = result
        function.argtypes = arguments
        return function

    def context(self):
        result = self.context_create()
        self.unregistered(result, True)
        registry = self.registry_create()
        self.register_dialects(registry)
        self.append_registry(result, registry)
        self.registry_destroy(registry)
        self.register_translations(result)
        return result

    def children(self, module):
        op = self.block_first(self.module_body(module))
        while op.ptr:
            yield op
            op = self.op_next(op)

    def passes(self, context, module, stages, *, verify_each=True):
        self.operation_passes(context, self.module_op(module), stages, verify_each=verify_each)

    def operation_passes(self, context, operation, stages, *, verify_each=True):
        manager = self.pm_create(context)
        self.verify_passes(manager, verify_each)
        errors = []
        callback = Callback(lambda text, data: errors.append(c.string_at(text.data, text.length)))
        pipeline = f"builtin.module({','.join(stages)})".encode()
        parsed = self.parse_pipeline(self.pm_inner(manager), ref(pipeline), callback, None).value
        succeeded = parsed and self.run_passes(manager, operation).value
        self.pm_destroy(manager)
        if not succeeded: raise ValueError(f"Native passes {stages} failed: {b''.join(errors).decode()}")

    @contextmanager
    def translated(self, module):
        context = self.llvm_context_create()
        output = self.llvm_translate(module, context)
        if not output:
            self.llvm_context_destroy(context)
            raise ValueError("LLVM translation failed")
        try:
            yield output
        finally:
            self.llvm_module_destroy(output)
            self.llvm_context_destroy(context)

    def llvm_ir(self, module, prepare=None):
        with self.translated(module) as output:
            if prepare: prepare(output)
            message = self.llvm_print(output)
            try: return c.string_at(message).decode()
            finally: self.llvm_message_destroy(message)

@cache
def library(): return Library()
