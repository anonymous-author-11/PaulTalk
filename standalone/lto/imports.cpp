#include "llvm/ADT/StringSet.h"
#include "llvm/Analysis/CGSCCPassManager.h"
#include "llvm/Bitcode/BitcodeReader.h"
#include "llvm/Bitcode/BitcodeWriter.h"
#include "llvm/CodeGen/CommandFlags.h"
#include "llvm/IR/InstIterator.h"
#include "llvm/IR/Instructions.h"
#include "llvm/IR/LLVMRemarkStreamer.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/Verifier.h"
#include "llvm/Linker/IRMover.h"
#include "llvm/Passes/PassBuilder.h"
#include "llvm/Passes/StandardInstrumentations.h"
#include "llvm/Support/FileSystem.h"
#include "llvm/Support/InitLLVM.h"
#include "llvm/Support/TargetSelect.h"
#include "llvm/Support/ToolOutputFile.h"
#include "llvm/Target/TargetMachine.h"
#include "llvm/Transforms/IPO/ExtractGV.h"
#include "llvm/Transforms/IPO/Inliner.h"

using namespace llvm;

static ExitOnError check("ptalk-lto: ");
#ifndef PTALK_SDK
static codegen::RegisterCodeGenFlags flags;
static cl::opt<std::string> output("o", cl::desc("Write optimized bitcode to this file"));
#endif

static void keepBodies(Module &module, const StringSet<> &selected) {
  SmallPtrSet<const GlobalObject *, 16> required;
  for (const auto &alias : module.aliases())
    required.insert(alias.getAliaseeObject());
  for (const auto &symbol : module.ifuncs())
    required.insert(symbol.getResolverFunction());

  // Retain declaration order, attributes and vtables. All three are inputs
  // to the optimizer even when it hasn't seen a function's body yet.
  std::vector<GlobalValue *> omit;
  for (Function &f : module)
    if (selected.contains(f.getName()) || required.contains(&f)) check(f.materialize());
  // The bitcode reader also materializes bodies needed by blockaddress constants.
  for (Function &f : module)
    if (f.isMaterializable()) omit.push_back(&f);
  ModuleAnalysisManager analyses;
  ExtractGVPass(omit, true, false).run(module, analyses);
  check(module.materializeAll());
}

static SmallVector<StringRef> directCalls(Module &module, Module &index, StringSet<> &selected) {
  SmallVector<StringRef> needed;
  for (Function &caller : module) {
    for (Instruction &i : instructions(caller)) {
      auto *call = dyn_cast<CallBase>(&i);
      auto *callee = call ? call->getCalledFunction() : nullptr;
      if (!callee || !callee->isDeclaration() || callee->isIntrinsic()) continue;
      auto *body = index.getFunction(callee->getName());
      // Inlining can use any ODR-equivalent definition of a shared function.
      if (body && !body->isDeclaration() && !body->isInterposable() && selected.insert(body->getName()).second)
        needed.push_back(body->getName());
    }
  }
  return needed;
}

#ifdef PTALK_SDK
// LLVMOptDriver already registers the codegen flags and owns -o.
extern "C" __declspec(dllexport) int ptalkImport(int argc, char **argv, const char *path) {
  StringRef output(path);
#else
int main(int argc, char **argv) {
  InitLLVM init(argc, argv);
#endif
  if (argc < 7) {
    errs() << "usage: ptalk-lto resolved.bc entry.bc remarks.yaml prefix cgscc suffix [LLVM options]\n";
    return 1;
  }
  InitializeAllTargetInfos();
  InitializeAllTargets();
  InitializeAllTargetMCs();
  SmallVector<const char *> options{argv[0]};
  options.append(argv + 7, argv + argc);
  cl::ParseCommandLineOptions(options.size(), options.data());
  LLVMContext ctx;
  std::unique_ptr<ToolOutputFile> remarks;
  if (StringRef(argv[3]) != "-")
    remarks = check(setupLLVMOptimizationRemarks(ctx, argv[3], "inline", "yaml", false));
  auto bitcode = check(errorOrToExpected(MemoryBuffer::getFile(argv[1])));
  auto open = [&] { return check(getLazyBitcodeModule(bitcode->getMemBufferRef(), ctx)); };
  auto index = open(), module = open();
  auto entry = check(errorOrToExpected(MemoryBuffer::getFile(argv[2])));
  auto roots = check(getLazyBitcodeModule(entry->getMemBufferRef(), ctx));
  StringSet<> selected;
  for (Function &f : *roots)
    if (!f.isDeclaration()) selected.insert(f.getName());
  keepBodies(*module, selected);
  auto target = check(codegen::createTargetMachineForTriple(module->getTargetTriple(), CodeGenOptLevel::Default));
  StringSet<> processed;
  bool imported = false;
  bool first = true;
  for (;;) {
    LoopAnalysisManager loops;
    FunctionAnalysisManager funcs;
    CGSCCAnalysisManager sccs;
    ModuleAnalysisManager mods;
    PassInstrumentationCallbacks callbacks;
    bool inlined = false;
    callbacks.registerAfterPassCallback([&](StringRef pass, Any, const PreservedAnalyses &pa) {
      if (pass == InlinerPass::name() && !pa.areAllPreserved()) inlined = true;
    });
    StandardInstrumentations instruments(ctx, false);
    instruments.registerCallbacks(callbacks, &mods);
    PassBuilder pb(target.get(), {}, std::nullopt, &callbacks);
    pb.registerLoopAnalyses(loops);
    pb.registerFunctionAnalyses(funcs);
    pb.registerCGSCCAnalyses(sccs);
    pb.registerModuleAnalyses(mods);
    pb.crossRegisterProxies(loops, funcs, sccs, mods);
    // Imported definitions require a fresh call graph. Recreate only LLVM's
    // no-rerun marker. The SCC passes invalidate it if they change the caller.
    for (Function &f : *module)
      if (processed.contains(f.getName()))
        funcs.getResult<ShouldNotRunFunctionPassesAnalysis>(f);
    ModulePassManager passes;
    if (first) check(pb.parsePassPipeline(passes, argv[4]));
    first = false;
    check(pb.parsePassPipeline(passes, argv[5]));
    passes.run(*module, mods);
    auto needed = directCalls(*module, *index, selected);
    processed.clear();
    // Inlining the last imports can expose a loop or a constant branch after
    // its simplification pass has run. Finish on the current IR before late O3.
    if (needed.empty() && imported && inlined) {
      imported = false;
      continue;
    }
    if (needed.empty()) {
      ModulePassManager finish;
      check(pb.parsePassPipeline(finish, argv[6]));
      finish.run(*module, mods);
      break;
    }
    // Import after returning from CGSCC. The next traversal constructs its
    // call graph from the updated module, including edges between new callees.
    for (Function &f : *module)
      if (!f.isDeclaration() && funcs.getCachedResult<ShouldNotRunFunctionPassesAnalysis>(f))
        processed.insert(f.getName());
    auto donor = open();
    SmallVector<GlobalValue *> bodies;
    for (auto name : needed) bodies.push_back(donor->getFunction(name));
    IRMover mover(*module);
    check(mover.move(std::move(donor), bodies, [](GlobalValue &v, IRMover::ValueAdder add) {
      if (!isa<Function>(v) && !v.isDeclaration()) add(v);
    }, false));
    imported = true;
  }
  if (verifyModule(*module, &errs())) return 1;
  if (output.empty()) {
    module->print(outs(), nullptr);
  } else {
    std::error_code ec;
    ToolOutputFile file(output, ec, sys::fs::OF_None);
    if (ec) { errs() << ec.message() << '\n'; return 1; }
    WriteBitcodeToFile(*module, file.os());
    file.os().close();
    if (file.os().has_error()) { errs() << file.os().error().message() << '\n'; return 1; }
    file.keep();
  }
  if (remarks) remarks->keep();
  return 0;
}
