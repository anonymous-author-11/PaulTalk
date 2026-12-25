cmake_minimum_required(VERSION 3.24)
if(NOT WIN32 OR NOT llvm OR NOT redist)
    message(FATAL_ERROR "Use -Dllvm=... -Dredist=... on Windows (see tools/sdk/README.md)")
endif()
get_filename_component(source "${CMAKE_CURRENT_LIST_DIR}/../.." ABSOLUTE)
if(NOT work)
    set(work "${source}/artifacts/sdk")
endif()
cmake_path(ABSOLUTE_PATH work NORMALIZE)
cmake_path(ABSOLUTE_PATH llvm NORMALIZE)
if(NOT output)
    set(output "${work}/dist")
endif()
set(cache "${work}/downloads")
set(backend "${work}/bin")
set(compiler "${backend}/ptalk.exe")
set(llvm_license "${llvm}/llvm/LICENSE.TXT")
set(config "${llvm}/build/lib/cmake")
set(native "${source}/temp_build/sdk-native")
set(host "${work}/host")
file(MAKE_DIRECTORY "${host}" "${backend}")

function(run)
    execute_process(COMMAND ${ARGV} WORKING_DIRECTORY "${source}" COMMAND_ERROR_IS_FATAL ANY)
endfunction()

run("${CMAKE_COMMAND}" -S standalone -B "${native}" -G Ninja
    -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_BUILD_TYPE=Release
    -DPTALK_SDK=ON "-DPTALK_OUTPUT=${backend}" "-DLLVM_DIR=${config}/llvm"
    "-DMLIR_DIR=${config}/mlir" "-DLLD_DIR=${config}/lld")
run("${CMAKE_COMMAND}" --build "${native}" --target ptalk_mlir -j 4)

# Generate fresh parser tables with the checked-in compiler.
set(ENV{PTALK_HOME} "${source}")
set(ENV{PTALK_PATH} "")
set(ENV{PATH} "${source}/executables;$ENV{PATH}")
set(seed "${source}/executables/ptalk.exe")
run("${seed}" compile lib/exhibits/parser_gen.ptalk --debug -o "${host}/parser_gen.exe")
run("${host}/parser_gen.exe" lib/lr/paultalk.grammar lib/lr/paultalk.messages
    "${host}/scalar_tables.ptalk")
set(ENV{COMPILER_SRC} "${source}/compiler")
set(ENV{FRONTEND_TABLES} "${host}")
set(ENV{TOOLS_SRC} "${source}/tools")
set(ENV{PTALK_PATH} "COMPILER_SRC;FRONTEND_TABLES;TOOLS_SRC")
run("${seed}" compile tools/sdk/paultalk.ptalk --debug
    --build-dir "${work}/cache" -o "${compiler}"
    -- "${backend}/ptalk_mlir.lib" bcrypt.lib /Brepro /debug:none,symtab)
if(NOT debug)
    set(optimize ON)
endif()
include("${CMAKE_CURRENT_LIST_DIR}/package.cmake")
