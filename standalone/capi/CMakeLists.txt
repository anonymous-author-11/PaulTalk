add_library(ptalk_mlir SHARED bridge.cpp layout.cpp passes.cpp string_ref.c)
llvm_map_components_to_libnames(native_libs native)
target_link_libraries(ptalk_mlir PRIVATE MLIRStandalone MLIRCAPIIR MLIRCAPITarget MLIRCAPIRegisterEverything MLIRCAPITransforms MLIRRewrite
    LLVMBitWriter LLVMIRReader LLVMLinker LLVMPasses LLVMNVPTXCodeGen ${native_libs})
set_target_properties(ptalk_mlir PROPERTIES
    RUNTIME_OUTPUT_DIRECTORY "${PROJECT_SOURCE_DIR}/../executables"
    LIBRARY_OUTPUT_DIRECTORY "${PROJECT_SOURCE_DIR}/../executables")

if(WIN32)
    target_sources(ptalk_mlir PRIVATE exports.def)
    set_target_properties(ptalk_mlir PROPERTIES
        ARCHIVE_OUTPUT_DIRECTORY "${PROJECT_SOURCE_DIR}/../executables")
else()
    file(STRINGS exports.def exports)
    list(REMOVE_ITEM exports EXPORTS)
    foreach(symbol IN LISTS exports)
        if(APPLE)
            target_link_options(ptalk_mlir PRIVATE "LINKER:-u,_${symbol}")
        else()
            target_link_options(ptalk_mlir PRIVATE "LINKER:--undefined=${symbol}")
        endif()
    endforeach()
endif()
