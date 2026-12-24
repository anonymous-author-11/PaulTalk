#include "Standalone/Rewrites.h"
#include "mlir/CAPI/IR.h"
#include "mlir/IR/PatternMatch.h"

using namespace mlir;

extern "C" void ptalkRegisterPasses() { mlir::custom::registerMyCustomPass(); }

extern "C" void ptalkRename(MlirOperation root, MlirAttribute replacements) {
  auto names = cast<DictionaryAttr>(unwrap(replacements));
  IRRewriter rewriter(unwrap(root)->getContext());
  unwrap(root)->walk([&](Operation *op) {
    auto name = names.getAs<StringAttr>(op->getName().getStringRef());
    if (!name) return;
    rewriter.setInsertionPoint(op);
    OperationState state(op->getLoc(), name.getValue());
    state.addOperands(op->getOperands());
    state.addTypes(op->getResultTypes());
    state.addAttributes(op->getAttrs());
    state.propertiesAttr = op->getPropertiesAsAttribute();
    state.addSuccessors(op->getSuccessors());
    for (auto &region : op->getRegions()) state.addRegion()->takeBody(region);
    auto *replacement = rewriter.create(state);
    rewriter.replaceOp(op, replacement->getResults());
  });
}
