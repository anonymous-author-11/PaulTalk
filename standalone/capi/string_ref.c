// MlirStringRef is passed indirectly by Win64 and in registers by other ABIs.
// Leave aggregate argument classification to the host C compiler.
#include "mlir-c/IR.h"
#include "mlir-c/Pass.h"
#include <stdio.h>
#include <string.h>

extern MlirModule ptalkParse(MlirContext context, MlirStringRef source);

static MlirStringRef string(const char *text) {
  return mlirStringRefCreate(text, strlen(text));
}

MlirModule ptalkParseBytes(MlirContext context, const char *data, intptr_t length) {
  return ptalkParse(context, mlirStringRefCreate(data, length));
}

MlirAttribute ptalkAttribute(MlirContext context, const char *text) {
  return mlirAttributeParseGet(context, string(text));
}

MlirAttribute ptalkGetAttribute(MlirOperation op, const char *name) {
  return mlirOperationGetAttributeByName(op, string(name));
}

void ptalkSetAttribute(MlirOperation op, const char *name, MlirAttribute attr) {
  mlirOperationSetAttributeByName(op, string(name), attr);
}

void ptalkRemoveAttribute(MlirOperation op, const char *name) {
  mlirOperationRemoveAttributeByName(op, string(name));
}

static void diagnostic(MlirStringRef text, void *stream) {
  fwrite(text.data, 1, text.length, stream);
}

bool ptalkParsePipeline(MlirOpPassManager manager, const char *text) {
  return mlirLogicalResultIsSuccess(mlirParsePassPipeline(
      manager, string(text), diagnostic, stderr));
}
