#include "mlir/CAPI/IR.h"
#include "mlir/Dialect/Arith/IR/Arith.h"
#include "mlir/Dialect/ControlFlow/IR/ControlFlowOps.h"
#include "mlir/Dialect/Func/IR/FuncOps.h"
#include "mlir/Dialect/LLVMIR/LLVMDialect.h"
#include "mlir/Dialect/PDLInterp/IR/PDLInterp.h"
#include "mlir/IR/PatternMatch.h"
#include "mlir/Rewrite/PatternApplicator.h"
#include "mlir/Transforms/GreedyPatternRewriteDriver.h"

using namespace mlir;

namespace {
// Construction helpers deliberately emit the same mid-level operations as lower.py.
// Existing PDL remains responsible for lowering those operations to LLVM.
class Layout {
  PatternRewriter &r;
  Location loc;

public:
  Type ptr, i64;
  Layout(PatternRewriter &r, Location loc) : r(r), loc(loc),
      ptr(LLVM::LLVMPointerType::get(r.getContext())), i64(r.getI64Type()) {}

  Operation *op(StringRef name, TypeRange types, ValueRange values = {}, ArrayRef<NamedAttribute> attrs = {}) {
    OperationState state(loc, name);
    state.addTypes(types);
    state.addOperands(values);
    state.addAttributes(attrs);
    return r.create(state);
  }
  NamedAttribute attr(StringRef name, Attribute value) { return r.getNamedAttr(name, value); }
  Value constant(int64_t value, unsigned width = 64) {
    return r.create<LLVM::ConstantOp>(loc, r.getIntegerType(width), r.getIntegerAttr(r.getIntegerType(width), value));
  }
  Value arithmetic(StringRef name, Value a, Value b) {
    return op("mid.arithmetic", a.getType(), {a, b}, {attr("op", r.getStringAttr(name))})->getResult(0);
  }
  Value equal(Value a, Value b) {
    return op("mid.comparison", r.getI1Type(), {a, b}, {attr("op", r.getStringAttr("EQ"))})->getResult(0);
  }
  Value pad(Value offset, Value alignment, Value zero) {
    Value remainder = r.create<arith::RemUIOp>(loc, offset, alignment);
    Value aligned = equal(remainder, zero);
    Value difference = arithmetic("SUB", alignment, remainder);
    return r.create<arith::SelectOp>(loc, aligned, zero, difference);
  }
  Value gep(Value base, Type element, int index) {
    return r.create<LLVM::GEPOp>(loc, ptr, element, base, ArrayRef<LLVM::GEPArg>{index});
  }
  Value load(Value address) { return r.create<LLVM::LoadOp>(loc, ptr, address); }
  Value call(StringRef name, Type type, ValueRange values) {
    auto results = type ? TypeRange(type) : TypeRange();
    auto call = r.create<LLVM::CallOp>(loc, results, name, values);
    return type ? call->getResult(0) : Value();
  }
  Value address(StringAttr name) {
    return op("mid.addr_of", ptr, {}, {attr("global_name", FlatSymbolRefAttr::get(name))})->getResult(0);
  }
  Value extract(Value value, int index, Type type) {
    return r.create<LLVM::ExtractValueOp>(loc, type, value, ArrayRef<int64_t>{index});
  }
  std::pair<Value, Value> size(Attribute field, Value data, int parameterOffset) {
    if (auto index = dyn_cast<IntegerAttr>(field)) {
      Value address = gep(data, ptr, index.getInt() + parameterOffset);
      Value parameter = parameterOffset ? load(address) : call("invariant_load", ptr, address);
      auto pair = LLVM::LLVMStructType::getLiteral(r.getContext(), {i64, i64});
      Value sized = op("mid.size", pair, parameter)->getResult(0);
      return {extract(sized, 0, i64), extract(sized, 1, i64)};
    }
    Value bytes = op("mid.type_size", i64, {}, {attr("typ", field)})->getResult(0);
    Value alignment = op("mid.type_alignment", i64, {}, {attr("typ", field)})->getResult(0);
    return {bytes, alignment};
  }
  // Integer entries name runtime type parameters. For fixed fields LLVM's
  // struct layout already includes the alignment and trailing padding.
  Type fixed(ArrayAttr fields) {
    SmallVector<Type> types;
    for (auto field : fields) {
      auto type = dyn_cast<TypeAttr>(field);
      if (!type) return {};
      types.push_back(type.getValue());
    }
    return LLVM::LLVMStructType::getLiteral(r.getContext(), types);
  }
  std::pair<Value, Value> size(ArrayAttr fields, Value params) {
    if (Type type = fixed(fields)) return size(TypeAttr::get(type), params, 1);
    Value zero = constant(0), end = zero, alignment = constant(1);
    for (auto field : fields) {
      auto [bytes, align] = size(field, params, 1);
      Value greater = r.create<arith::CmpIOp>(loc, arith::CmpIPredicate::ugt, align, alignment);
      alignment = r.create<arith::SelectOp>(loc, greater, align, alignment);
      end = arithmetic("ADD", end, arithmetic("ADD", bytes, pad(end, align, zero)));
    }
    return {arithmetic("ADD", end, pad(end, alignment, zero)), alignment};
  }
  Value field(Value data, ArrayAttr fields, unsigned index) {
    if (Type type = fixed(fields))
      return r.create<LLVM::GEPOp>(loc, ptr, type, data, ArrayRef<LLVM::GEPArg>{0, int32_t(index)});
    Value offset = constant(0), zero = constant(0), alignment;
    for (unsigned i = 0; i <= index; ++i) {
      auto [bytes, align] = size(fields[i], data, 0);
      alignment = align;
      if (i == index) break;
      Value padding = pad(offset, alignment, zero);
      offset = arithmetic("ADD", offset, arithmetic("ADD", bytes, padding));
    }
    Value final = arithmetic("ADD", offset, pad(offset, alignment, zero));
    return r.create<LLVM::GEPOp>(loc, ptr, r.getI8Type(), data, ArrayRef<LLVM::GEPArg>{final});
  }
  Value boxingParameter(Operation *source, Value data, Value field, Attribute stored) {
    if (auto name = source->getAttrOfType<StringAttr>("parameterization"))
      return gep(address(name), ptr, 1);
    if (auto index = dyn_cast<IntegerAttr>(stored)) return load(gep(data, ptr, index.getInt()));
    return field;
  }
  Value boxingFunction(Operation *source, Value parameter, Attribute stored, int index) {
    Value specialized;
    if (source->hasAttr("parameterization") || isa<IntegerAttr>(stored)) specialized = load(parameter);
    else specialized = address(source->getAttrOfType<StringAttr>("specialized_name"));
    return load(gep(specialized, ptr, index));
  }
};

void dataSize(PatternRewriter &r, Operation *source) {
  auto loc = source->getLoc();
  Layout b(r, loc);
  auto pair = LLVM::LLVMStructType::getLiteral(r.getContext(), {b.i64, b.i64});
  auto type = LLVM::LLVMFunctionType::get(pair, {b.ptr});
  auto fn = r.create<LLVM::LLVMFuncOp>(loc, source->getAttrOfType<StringAttr>("meth_name").getValue(), type);
  auto *entry = fn.addEntryBlock(r);
  r.setInsertionPointToStart(entry);
  auto [final, alignment] = b.size(source->getAttrOfType<ArrayAttr>("types"), entry->getArgument(0));
  Value result = r.create<LLVM::UndefOp>(loc, pair);
  result = r.create<LLVM::InsertValueOp>(loc, result, final, ArrayRef<int64_t>{0});
  result = r.create<LLVM::InsertValueOp>(loc, result, alignment, ArrayRef<int64_t>{1});
  r.create<LLVM::ReturnOp>(loc, result);
  r.eraseOp(source);
}

void accessor(PatternRewriter &r, Operation *source, bool setter, Attribute fieldTbaa) {
  auto loc = source->getLoc();
  Layout b(r, loc);
  auto valueType = source->getAttrOfType<TypeAttr>("original_type").getValue();
  auto fields = source->getAttrOfType<ArrayAttr>("types");
  auto index = source->getAttrOfType<IntegerAttr>("offset").getInt();
  SmallVector<Type> inputs{b.ptr}, outputs;
  if (setter) inputs.push_back(valueType);
  else outputs.push_back(valueType);
  auto type = r.getFunctionType(inputs, outputs);
  auto fn = r.create<func::FuncOp>(loc, source->getAttrOfType<StringAttr>("meth_name").getValue(), type);
  auto *entry = fn.addEntryBlock();
  r.setInsertionPointToStart(entry);
  Value data = entry->getArgument(0), field = b.field(data, fields, index), result;
  Operation *access;
  if (source->hasAttr(setter ? "unbox" : "box")) {
    Value parameter = b.boxingParameter(source, data, field, fields[index]);
    Value function = b.boxingFunction(source, parameter, fields[index], setter ? 8 : 7);
    if (setter) b.call("unbox_wrapper", {}, {function, entry->getArgument(1), parameter, field});
    else result = b.call("box_wrapper", valueType, {function, field, parameter});
  } else if (setter) {
    Value wrapped = b.op("mid.wrap", b.ptr, entry->getArgument(1))->getResult(0);
    access = b.op("mid.memcpy", {}, {wrapped, field}, {b.attr("type", TypeAttr::get(valueType))});
    access->setAttr("tbaa", fieldTbaa);
  } else {
    access = b.op("mid.unwrap", valueType, field);
    access->setAttr("tbaa", fieldTbaa);
    result = access->getResult(0);
  }
  r.create<func::ReturnOp>(loc, result ? ValueRange(result) : ValueRange());
  r.eraseOp(source);
}

void hiddenRegion(PatternRewriter &r, Operation *source) {
  Layout b(r, source->getLoc());
  Value data = b.extract(source->getOperand(0), 1, b.ptr);
  auto fields = source->getAttrOfType<ArrayAttr>("types");
  auto index = source->getAttrOfType<IntegerAttr>("offset").getInt();
  r.replaceOp(source, b.load(b.field(data, fields, index)));
}

Operation *body(PatternRewriter &r, Operation *source) {
  OperationState state(source->getLoc(), source->getName());
  state.addAttributes(source->getAttrs());
  state.propertiesAttr = source->getPropertiesAsAttribute();
  state.addRegion();
  auto *result = r.create(state);
  r.createBlock(&result->getRegion(0));
  r.eraseOp(source);
  return result;
}

Value constantArray(PatternRewriter &r, ArrayAttr items, Type type, BoolAttr zeroIntegers) {
  auto loc = r.getUnknownLoc();
  auto element = cast<LLVM::LLVMArrayType>(type).getElementType();
  Value result = r.create<LLVM::UndefOp>(loc, type);
  Layout b(r, loc);
  for (auto [i, item] : llvm::enumerate(items)) {
    Value value;
    if (auto symbol = dyn_cast<SymbolRefAttr>(item))
      value = b.op("mid.addr_of", element, {}, {b.attr("global_name", symbol)})->getResult(0);
    else if (zeroIntegers.getValue()) value = r.create<LLVM::ZeroOp>(loc, element);
    else {
      auto integer = cast<IntegerAttr>(item);
      value = r.create<LLVM::ConstantOp>(loc, integer.getType(), integer);
      if (isa<LLVM::LLVMPointerType>(element)) value = r.create<LLVM::IntToPtrOp>(loc, element, value);
    }
    result = r.create<LLVM::InsertValueOp>(loc, result, value, ArrayRef<int64_t>{int64_t(i)});
  }
  return result;
}

// Region-table widths depend on formal type parameters, not loop values. Keep
// their stack storage per invocation; the table stores remain at each call site.
bool regionSize(Value value, Block &entry, llvm::SmallPtrSetImpl<Operation *> &seen,
                SmallVectorImpl<Operation *> &ops) {
  if (auto arg = dyn_cast<BlockArgument>(value)) return arg.getOwner() == &entry;
  auto *op = value.getDefiningOp();
  if (op->getBlock() == &entry || !seen.insert(op).second) return true;
  StringRef name = op->getName().getStringRef();
  if (name != "mid.region_size" && name != "mid.region_sum" && name != "mid.get_type_field" &&
      name != "mid.parameterization_indexation" && name != "mid.wrap" &&
      !isa<UnrealizedConversionCastOp, LLVM::GEPOp, LLVM::LoadOp, LLVM::ConstantOp, arith::ConstantOp>(op)) return false;
  for (Value operand : op->getOperands())
    if (!regionSize(operand, entry, seen, ops)) return false;
  ops.push_back(op);
  return true;
}

void hoistRegionTables(PatternRewriter &r, Operation *fn) {
  Block &entry = fn->getRegion(0).front();
  SmallVector<Operation *> tables;
  fn->walk([&](Operation *op) {
    if (op->getName().getStringRef() == "mid.region_group" && op->getBlock() != &entry)
      tables.push_back(op);
  });
  for (auto *table : tables) {
    llvm::SmallPtrSet<Operation *, 16> seen;
    SmallVector<Operation *> ops;
    if (!regionSize(table->getOperand(0), entry, seen, ops)) continue;
    auto *before = entry.findAncestorOpInBlock(*table);
    if (!before) before = entry.getTerminator();
    for (auto *op : ops) r.moveOpBefore(op, before);
    r.moveOpBefore(table, before);
  }
}

void function(PatternRewriter &r, Operation *source) {
  auto loc = source->getLoc();
  Layout b(r, loc);
  auto &body = source->getRegion(0);
  auto resultType = source->getAttrOfType<TypeAttr>("result_type").getValue();
  bool hasResult = !isa<LLVM::LLVMVoidType>(resultType);
  auto *exit = new Block;
  if (hasResult) exit->addArgument(b.ptr, loc);
  SmallVector<Operation *> returns;
  for (auto &block : body)
    for (auto &op : block)
      if (op.getName().getStringRef() == "mid.return") returns.push_back(&op);
  for (auto *op : returns) {
    if (auto *next = op->getNextNode())
      r.splitBlock(op->getBlock(), next->getIterator());
    r.setInsertionPoint(op);
    r.replaceOpWithNewOp<cf::BranchOp>(op, exit, hasResult ? op->getOperands() : ValueRange());
  }
  auto &last = body.back();
  if (last.empty() || !last.back().hasTrait<OpTrait::IsTerminator>()) {
    r.setInsertionPointToEnd(&last);
    if (hasResult) r.create<LLVM::UnreachableOp>(loc);
    else r.create<cf::BranchOp>(loc, exit);
  }
  body.push_back(exit);
  r.setInsertionPointToStart(exit);
  Value result;
  if (hasResult) result = b.op("mid.unwrap", resultType, exit->getArgument(0))->getResult(0);
  r.create<func::ReturnOp>(loc, result ? ValueRange(result) : ValueRange());
  r.setInsertionPoint(source);
  auto outputs = hasResult ? TypeRange(resultType) : TypeRange();
  auto type = r.getFunctionType(body.front().getArgumentTypes(), outputs);
  auto fn = r.create<func::FuncOp>(loc, source->getAttrOfType<StringAttr>("func_name").getValue(), type);
  if (source->hasAttr("type_context")) fn.setArgAttr(0, "llvm.nest", r.getUnitAttr());
  fn.getBody().takeBody(body);
  r.eraseOp(source);
}

static void captureTypes(PatternRewriter &r, Operation *source) {
  Layout b(r, source->getLoc());
  auto segments = source->getAttrOfType<DenseI32ArrayAttr>("operandSegmentSizes");
  unsigned regionCount = segments[0];
  auto values = source->getOperands().drop_front(regionCount);
  auto type = LLVM::LLVMArrayType::get(b.ptr, values.size());
  auto storage = b.op("mid.malloc", b.ptr, source->getOperands().take_front(regionCount),
                      {b.attr("typ", TypeAttr::get(type))})->getResult(0);
  for (auto [index, value] : llvm::enumerate(values)) {
    auto slot = b.gep(storage, b.ptr, index);
    r.create<LLVM::StoreOp>(source->getLoc(), value, slot);
  }
  b.op("mid.invariant", b.ptr, storage, {b.attr("num_bytes", r.getI64IntegerAttr(values.size() * 8))});
  r.replaceOp(source, storage);
}

void cacheFunction(PatternRewriter &r, Operation *source, StringRef name) {
  auto loc = source->getLoc();
  Layout b(r, loc);
  SmallVector<Type> inputs{b.ptr};
  llvm::append_range(inputs, source->getOperandTypes());
  auto type = LLVM::LLVMFunctionType::get(b.ptr, inputs);
  auto fn = r.create<LLVM::LLVMFuncOp>(loc, name, type, LLVM::Linkage::LinkonceODR);
  fn.setAlwaysInline(true);
  fn.setVisibility_(LLVM::Visibility::Hidden);
  auto *entry = fn.addEntryBlock(r);
  auto values = entry->getArguments().drop_front();
  auto *done = r.createBlock(&fn.getBody(), fn.getBody().end(), {b.ptr}, {loc});
  Value result = done->getArgument(0);
  auto *search = r.createBlock(done, {b.ptr}, {loc});
  auto *compare = r.createBlock(done);
  auto *advance = r.createBlock(done);
  auto *create = r.createBlock(done);
  r.setInsertionPointToEnd(entry);
  Value head = entry->getArgument(0);
  Value first = b.load(head), null = r.create<LLVM::ZeroOp>(loc, b.ptr);
  r.create<LLVM::BrOp>(loc, first, search);
  r.setInsertionPointToStart(search);
  Value node = search->getArgument(0);
  Value empty = r.create<LLVM::ICmpOp>(loc, LLVM::ICmpPredicate::eq, node, null);
  r.create<LLVM::CondBrOp>(loc, empty, create, compare);
  r.setInsertionPointToStart(compare);
  Value same = b.constant(1, 1);
  for (auto [index, value] : llvm::enumerate(values)) {
    Value old = r.create<LLVM::LoadOp>(loc, value.getType(), b.gep(node, b.ptr, index + 1), 8);
    Value equal = r.create<LLVM::ICmpOp>(loc, LLVM::ICmpPredicate::eq, old, value);
    same = r.create<LLVM::AndOp>(loc, same, equal);
  }
  Value header = b.gep(node, b.ptr, 1);
  r.create<LLVM::CondBrOp>(loc, same, done, ValueRange(header), advance, ValueRange());
  r.setInsertionPointToStart(advance);
  auto back = r.create<LLVM::BrOp>(loc, b.load(node), search);
  back.setLoopAnnotationAttr(LLVM::LoopAnnotationAttr::get(r.getContext(), {}, {}, {}, {}, {}, {}, {}, {}, {}, {},
                                                         r.getBoolAttr(true), {}, {}, {}, {}));
  r.setInsertionPointToStart(create);
  Value bytes = b.constant((values.size() + 2) * 8);
  Value record = b.call("new_type", b.ptr, {head, bytes});
  for (auto [index, value] : llvm::enumerate(values))
    r.create<LLVM::StoreOp>(loc, value, b.gep(record, b.ptr, index), 8);
  r.create<LLVM::StoreOp>(loc, null, b.gep(record, b.ptr, values.size()), 8);
  b.op("mid.invariant", b.ptr, record, {b.attr("num_bytes", r.getI64IntegerAttr((values.size() + 1) * 8))});
  r.create<LLVM::BrOp>(loc, record, done);
  r.setInsertionPointToStart(done);
  r.create<LLVM::ReturnOp>(loc, b.gep(result, b.ptr, 1));
}

void typeCache(PatternRewriter &r, Operation *source) {
  auto loc = source->getLoc();
  Layout b(r, loc);
  auto module = source->getParentOfType<ModuleOp>();
  auto name = source->getAttrOfType<StringAttr>("cache");
  auto function = "_cached_type_" + std::to_string(source->getNumOperands());
  {
    OpBuilder::InsertionGuard guard(r);
    r.setInsertionPointToStart(module.getBody());
    if (!SymbolTable::lookupSymbolIn(module, function)) cacheFunction(r, source, function);
    r.setInsertionPointToStart(module.getBody());
    if (!SymbolTable::lookupSymbolIn(module, name)) {
      auto global = r.create<LLVM::GlobalOp>(loc, b.ptr, false, LLVM::Linkage::LinkonceODR,
                                           name.getValue(), Attribute(), 8, 0, true, true);
      r.createBlock(&global.getInitializerRegion());
      r.create<LLVM::ReturnOp>(loc, r.create<LLVM::ZeroOp>(loc, b.ptr).getResult());
    }
  }
  Value head = r.create<LLVM::ThreadlocalAddressOp>(loc, b.ptr, b.address(name));
  SmallVector<Value> values{head};
  llvm::append_range(values, source->getOperands());
  r.replaceOp(source, b.call(function, b.ptr, values));
}

} // namespace

extern "C" void *ptalkCompilePatterns(MlirModule module, MlirAttribute metadata) {
  auto patternModule = unwrap(module);
  auto *ctx = patternModule.getContext();
  ctx->loadDialect<pdl_interp::PDLInterpDialect, arith::ArithDialect, cf::ControlFlowDialect,
      func::FuncDialect, LLVM::LLVMDialect>();
  RewritePatternSet patterns(ctx);
  patterns.getPDLPatterns().registerRewriteFunction("data_size", dataSize);
  patterns.getPDLPatterns().registerRewriteFunction("hidden_region", hiddenRegion);
  patterns.getPDLPatterns().registerRewriteFunction("array", constantArray);
  patterns.getPDLPatterns().registerRewriteFunction("array_type", [](PatternRewriter &, ArrayAttr values, Type type) -> Type {
    return LLVM::LLVMArrayType::get(type, values.size());
  });
  patterns.getPDLPatterns().registerRewriteFunction("struct_type", [](PatternRewriter &r, TypeRange types) -> Type {
    return LLVM::LLVMStructType::getLiteral(r.getContext(), llvm::to_vector(types));
  });
  patterns.getPDLPatterns().registerRewriteFunction("attribute", [](PatternRewriter &, Type type) -> Attribute {
    return TypeAttr::get(type);
  });
  patterns.getPDLPatterns().registerRewriteFunction("suffix", [](PatternRewriter &r, StringAttr name, StringAttr suffix) -> Attribute {
    return r.getStringAttr(name.getValue() + suffix.getValue());
  });
  patterns.getPDLPatterns().registerRewriteFunction("count", [](PatternRewriter &r, ArrayAttr values) -> Attribute {
    return r.getI64IntegerAttr(values.size() - 1);
  });
  patterns.getPDLPatterns().registerRewriteFunction("before", [](PatternRewriter &r, Operation *op) {
    r.setInsertionPoint(op);
  });
  patterns.getPDLPatterns().registerRewriteFunction("body", body);
  patterns.getPDLPatterns().registerRewriteFunction("function", function);
  patterns.getPDLPatterns().registerRewriteFunction("capture_types", captureTypes);
  patterns.getPDLPatterns().registerRewriteFunction("type_cache", typeCache);
  auto fields = cast<DictionaryAttr>(unwrap(metadata));
  auto tbaa = fields.get("field_tbaa");
  patterns.getPDLPatterns().registerRewriteFunction("getter", [tbaa](PatternRewriter &r, Operation *op) {
    accessor(r, op, false, tbaa);
  });
  patterns.getPDLPatterns().registerRewriteFunction("setter", [tbaa](PatternRewriter &r, Operation *op) {
    accessor(r, op, true, tbaa);
  });
  patterns.getPDLPatterns().registerRewriteFunction("type", [](PatternRewriter &, TypeAttr attr) {
    return attr.getValue();
  });
  patterns.getPDLPatterns().registerRewriteFunction("symbol", [](PatternRewriter &, StringAttr attr) -> Attribute {
    return FlatSymbolRefAttr::get(attr);
  });
  patterns.getPDLPatterns().registerRewriteFunction("index", [](PatternRewriter &r, IntegerAttr attr) -> Attribute {
    return r.getDenseI32ArrayAttr({int32_t(attr.getInt())});
  });
  patterns.add(PDLPatternModule(patternModule));
  return new FrozenRewritePatternSet(std::move(patterns));
}

extern "C" void ptalkLower(MlirOperation root, void *compiled) {
  auto &patterns = *static_cast<FrozenRewritePatternSet *>(compiled);
  PatternApplicator applicator(patterns);
  applicator.applyDefaultCostModel();
  // Most operations already belong to the target dialect. Avoid entering
  // the PDL interpreter when no pattern can start at this operation.
  DenseSet<OperationName> roots;
  bool any = false;
  applicator.walkAllPatterns([&](const Pattern &pattern) {
    if (auto name = pattern.getRootKind()) roots.insert(*name);
    else any = true;
  });
  PatternRewriter rewriter(unwrap(root)->getContext());
  unwrap(root)->walk([&](Operation *op) {
    if (op->getName().getStringRef() == "mid.func") hoistRegionTables(rewriter, op);
  });
  bool changed;
  do {
    changed = false;
    unwrap(root)->walk([&](Operation *op) {
      if (!any && !roots.contains(op->getName())) return;
      rewriter.setInsertionPoint(op);
      changed |= succeeded(applicator.matchAndRewrite(op, rewriter));
    });
  } while (changed);
}

extern "C" void ptalkDestroyPatterns(void *compiled) {
  delete static_cast<FrozenRewritePatternSet *>(compiled);
}
