#include "lld/Common/Driver.h"
#include "llvm/CodeGen/CommandFlags.h"
#include "llvm/IR/Module.h"
#include "llvm/Target/TargetMachine.h"
#include "llvm/Support/CommandLine.h"
#include "llvm/Support/TargetSelect.h"
#include "llvm/Transforms/IPO/ExtractGV.h"

using namespace llvm;
LLD_HAS_DRIVER(coff)

// LLVM 20 exposes the opt driver through LLVMOptDriver, without a public header.
namespace llvm { class PassBuilder; }
extern "C" int optMain(int, char **, ArrayRef<std::function<void(PassBuilder &)>>);

// InitLLVM reconstructs argv from the Windows process command line, including
// the switch that selected this worker in the PaulTalk executable.
static cl::opt<bool> optWorker("ptalk-opt", cl::Hidden);

// Each driver runs in its own worker. Both use process-global command-line state.
extern "C" __declspec(dllexport) int ptalkOpt(int argc, char **argv) {
  return optMain(argc, argv, {});
}

extern "C" __declspec(dllexport) int ptalkLink(int argc, const char **argv) {
  return lld::coff::link({argv, size_t(argc)}, outs(), errs(), false, false) ? 0 : 1;
}

extern "C" __declspec(dllexport) void ptalkInitializeTargets() {
  InitializeAllTargetInfos();
  InitializeAllTargets();
  InitializeAllTargetMCs();
  InitializeAllAsmParsers();
  InitializeAllAsmPrinters();
}

// Honor the same target options as llc, including FP contraction and extensions.
extern "C" __declspec(dllexport) TargetMachine *ptalkReleaseMachine(const char *triple) {
  auto machine = codegen::createTargetMachineForTriple(triple, CodeGenOptLevel::Aggressive);
  if (machine)
    return machine->release();
  logAllUnhandledErrors(machine.takeError(), errs());
  return nullptr;
}

extern "C" __declspec(dllexport) void ptalkExtract(LLVMModuleRef module,
    LLVMValueRef *values, unsigned count, bool remove) {
  std::vector<GlobalValue *> selected;
  if (remove) {
    for (auto &function : *unwrap(module))
      selected.push_back(&function);
  } else {
    for (unsigned i = 0; i < count; ++i)
      selected.push_back(unwrap<GlobalValue>(values[i]));
  }
  ModuleAnalysisManager analyses;
  ExtractGVPass(selected, remove).run(*unwrap(module), analyses);
}
