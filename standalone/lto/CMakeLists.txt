add_executable(ptalk-lto imports.cpp)
llvm_map_components_to_libnames(target_libs ${LLVM_TARGETS_TO_BUILD})
target_link_libraries(ptalk-lto PRIVATE LLVMLinker LLVMPasses ${target_libs})
set_target_properties(ptalk-lto PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${PROJECT_SOURCE_DIR}/../executables")
