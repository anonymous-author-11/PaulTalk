cmake_minimum_required(VERSION 3.24)
get_filename_component(source "${CMAKE_CURRENT_LIST_DIR}/../.." ABSOLUTE)
foreach(key compiler backend redist llvm_license output cache host)
    if(NOT DEFINED ${key})
        message(FATAL_ERROR "Missing -D${key}=... (see tools/sdk/README.md)")
    endif()
    cmake_path(ABSOLUTE_PATH ${key} NORMALIZE)
endforeach()

execute_process(COMMAND "${compiler}" --version OUTPUT_VARIABLE label
                OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
if(NOT label MATCHES "^PaulTalk ([0-9][0-9a-z.-]*)$")
    message(FATAL_ERROR "Unexpected compiler version: ${label}")
endif()
set(name "paultalk-${CMAKE_MATCH_1}-windows-x86_64")
set(kit "${output}/${name}")
if(EXISTS "${kit}" OR EXISTS "${kit}.zip")
    message(FATAL_ERROR "Choose a fresh output directory. ${name} already exists here.")
endif()
include("${CMAKE_CURRENT_LIST_DIR}/windows.cmake")

file(MAKE_DIRECTORY "${kit}/bin")
file(COPY_FILE "${compiler}" "${kit}/bin/ptalk.exe")
file(COPY "${backend}/ptalk_mlir.dll" "${redist}/msvcp140.dll"
          "${redist}/vcruntime140.dll" "${redist}/vcruntime140_1.dll"
     DESTINATION "${kit}/bin")
file(COPY "${backend}/ptalk_mlir.lib" DESTINATION "${kit}/runtime/windows")
foreach(file utils coro_runtime region_frames type_cache gc_allocator bump_allocator
             region_runtime borrow_runtime compaction no_region_runtime win_utils wrappers
             region_profile profile_windows posix_utils profile_posix linux_utils
             darwin_utils darwin_intel darwin_apple)
    file(COPY "${source}/data_files/${file}.ll" DESTINATION "${kit}/runtime")
endforeach()
foreach(file lowering patterns outline vectors heap)
    file(COPY "${source}/data_files/${file}.mlir" DESTINATION "${kit}/runtime")
endforeach()

# The public SDK contains the native compiler's sources. Its Python bootstrap,
# test fixtures, private build products and archived experiments stay behind.
function(sources folder)
    file(GLOB_RECURSE files RELATIVE "${source}" "${source}/${folder}/*.ptalk" ${ARGN})
    foreach(file IN LISTS files)
        if(file MATCHES "^(lib/(old_hashmaps|exhibits)/|lib/tests.ptalk$|compiler/bootstrap/)")
            continue()
        endif()
        get_filename_component(dir "${file}" DIRECTORY)
        file(COPY "${source}/${file}" DESTINATION "${kit}/${dir}")
    endforeach()
endfunction()
sources(lib "${source}/lib/*.md")
sources(compiler)
sources(tools/sdk)
sources(tools/compact)
file(COPY "${source}/lib/lr/paultalk.grammar" "${source}/lib/lr/paultalk.messages"
     DESTINATION "${kit}/lib/lr")
file(COPY "${source}/lib/exhibits/parser_gen.ptalk" DESTINATION "${kit}/tools")
file(COPY "${source}/intro.ptalk" "${source}/tools/sdk/README.txt"
          "${source}/tools/sdk/rebuild.cmd" DESTINATION "${kit}")
file(COPY "${source}/lib/exhibits/helloworld.ptalk" DESTINATION "${kit}/examples")
sources(examples/relay)
file(COPY "${source}/examples/relay/public" DESTINATION "${kit}/examples/relay"
     FILES_MATCHING PATTERN "*.html" PATTERN "*.css" PATTERN "*.js")

file(READ "${source}/README.md" readme)
string(REGEX MATCH "MIT License\n\nCopyright[^`]+" license "${readme}")
if(NOT license)
    message(FATAL_ERROR "PaulTalk's license was not found in README.md")
endif()
file(WRITE "${kit}/licenses/PaulTalk.txt" "${license}")
file(COPY_FILE "${llvm_license}" "${kit}/licenses/LLVM.txt")
file(COPY_FILE "${source}/standalone/LICENSE.txt" "${kit}/licenses/MLIR-template.txt")
include("${CMAKE_CURRENT_LIST_DIR}/docs.cmake")
# Preserve the editable PDL sources. MLIR can read the interpreter form
# directly when its source digest matches, including after SDK relocation.
file(MAKE_DIRECTORY "${kit}/runtime/compiled")
foreach(rules heap patterns lowering)
    file(SHA256 "${kit}/runtime/${rules}.mlir" key)
    execute_process(
        COMMAND "${mlir_opt}" --allow-unregistered-dialect --convert-pdl-to-pdl-interp
            --strip-debuginfo --emit-bytecode "${rules}.mlir" -o "compiled/${key}.mlirbc"
        WORKING_DIRECTORY "${kit}/runtime" COMMAND_ERROR_IS_FATAL ANY)
endforeach()
if(optimize)
    # Build the distributable executable with the very toolchain being shipped.
    # An explicit target avoids using features specific to the build machine.
    set(ENV{COMPILER_SRC} "${kit}/compiler")
    set(ENV{TOOLS_SRC} "${kit}/tools")
    set(ENV{PTALK_PATH} "COMPILER_SRC;FRONTEND_TABLES;TOOLS_SRC")
    set(ENV{PTALK_HOME} "")
    set(ENV{PATH} "$ENV{SystemRoot}/System32;$ENV{SystemRoot}")
    set(ENV{LIB} "")
    set(ENV{INCLUDE} "")
    execute_process(
        COMMAND "${kit}/bin/ptalk.exe" compile tools/sdk/paultalk.ptalk
            --target x86_64-pc-windows-msvc --build-dir "${cache}/compiler" -j 4
            -o bin/optimized.exe -- runtime/windows/ptalk_mlir.lib "${host}/optimized.res"
            /Brepro /debug:none,symtab
        WORKING_DIRECTORY "${kit}" COMMAND_ERROR_IS_FATAL ANY)
    file(RENAME "${kit}/bin/optimized.exe" "${kit}/bin/ptalk.exe")
endif()
execute_process(COMMAND "${kit}/bin/ptalk.exe" --version COMMAND_ERROR_IS_FATAL ANY)
include("${CMAKE_CURRENT_LIST_DIR}/precompile.cmake")
execute_process(COMMAND "${CMAKE_COMMAND}" -E tar cf "${name}.zip" --format=zip "${name}"
                WORKING_DIRECTORY "${output}" COMMAND_ERROR_IS_FATAL ANY)
file(SHA256 "${kit}.zip" checksum)
file(WRITE "${kit}.zip.sha256" "${checksum}  ${name}.zip\n")
message(STATUS "${kit}.zip  ${checksum}")
