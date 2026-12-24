#include "mlir/CAPI/IR.h"
#include "mlir/Parser/Parser.h"
#include "llvm-c/Target.h"
#include "llvm/IR/LegacyPassManager.h"
#include "llvm/IR/Module.h"
#include "llvm/Linker/Linker.h"
#include "llvm/Pass.h"
#include "llvm/Support/CommandLine.h"
#include "llvm/Support/Threading.h"
#include "llvm/Transforms/Utils/SplitModule.h"

// This is the legacy -alloca-hoisting pass used by the development pipeline.
namespace llvm { FunctionPass *createAllocaHoisting(); }

extern "C" void ptalkHoistAllocas(LLVMModuleRef module) {
  llvm::legacy::PassManager passes;
  passes.add(llvm::createAllocaHoisting());
  passes.run(*llvm::unwrap(module));
}

extern "C" void ptalkSplitModule(LLVMModuleRef module, unsigned count,
                                LLVMModuleRef *parts) {
  llvm::SplitModule(*llvm::unwrap(module), count, [&](std::unique_ptr<llvm::Module> part) {
    *parts++ = llvm::wrap(part.release());
  }, /*PreserveLocals=*/true);
}

// Reuse LLVM's type map across all the inputs to one link. LLVMLinkModules2
// constructs a new Linker and walks the combined module on every invocation.
extern "C" llvm::Linker *ptalkCreateLinker(LLVMModuleRef destination) {
  return new llvm::Linker(*llvm::unwrap(destination));
}

extern "C" bool ptalkLinkModule(llvm::Linker *linker, LLVMModuleRef source) {
  return !linker->linkInModule(std::unique_ptr<llvm::Module>(llvm::unwrap(source)));
}

extern "C" void ptalkDisposeLinker(llvm::Linker *linker) {
  delete linker;
}

extern "C" bool ptalkLinkNeeded(LLVMModuleRef destination, LLVMModuleRef source) {
  return !llvm::Linker::linkModules(*llvm::unwrap(destination),
      std::unique_ptr<llvm::Module>(llvm::unwrap(source)), llvm::Linker::LinkOnlyNeeded);
}

extern "C" bool ptalkInitializeNativeTarget() {
  return !LLVMInitializeNativeTarget() && !LLVMInitializeNativeAsmPrinter() &&
         !LLVMInitializeNativeAsmParser();
}

extern "C" void ptalkResetOptions() {
  llvm::cl::ResetAllOptionOccurrences();
}

extern "C" unsigned ptalkHardwareThreads() {
  return llvm::hardware_concurrency().compute_thread_count();
}

extern "C" MlirModule ptalkParse(MlirContext context, MlirStringRef text) {
  mlir::ParserConfig config(unwrap(context), false);
  auto module = mlir::parseSourceString<mlir::ModuleOp>(llvm::StringRef(text.data, text.length), config);
  return module ? wrap(module.release()) : MlirModule{nullptr};
}

// The MLIR C API exposes Operation::getLoc but not setLoc. Expand the
// frontend's (byte offset, line, column) runs once, before any rewriting.
extern "C" void ptalkSourceLocations(MlirModule module, const char *text,
                                     const char *file, const int32_t *runs,
                                     intptr_t count) {
  auto op = unwrap(module);
  auto unknown = mlir::UnknownLoc::get(op.getContext());
  auto name = mlir::StringAttr::get(op.getContext(), file);
  llvm::SmallVector<mlir::Location> lines{unknown};
  mlir::Location current = unknown;
  const char *start = text;
  for (intptr_t i = 0; i < count; ++i, runs += 3) {
    const char *end = text + runs[0];
    lines.append(std::count(start, end, '\n'), current);
    start = end;
    current = runs[1] ? mlir::Location(mlir::FileLineColLoc::get(name, runs[1], runs[2]))
                      : mlir::Location(unknown);
  }
  op.walk([&](mlir::Operation *inst) {
    // Explicit fused locations carry the enclosing routine's debug scope.
    if (auto loc = llvm::dyn_cast<mlir::FileLineColLoc>(inst->getLoc())) {
      unsigned line = loc.getLine();
      inst->setLoc(line < lines.size() ? lines[line] : unknown);
    }
  });
}

extern "C" void ptalkPrint(MlirOperation op, MlirStringCallback callback, void *data) {
  std::string text;
  llvm::raw_string_ostream stream(text);
  unwrap(op)->print(stream, mlir::OpPrintingFlags().printGenericOpForm().useLocalScope());
  callback(mlirStringRefCreate(text.data(), text.size()), data);
}
