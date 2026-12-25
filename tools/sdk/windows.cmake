# Only the SDK builder downloads packages. Select files explicitly so a new
# upstream package cannot silently add tools or dependencies to the SDK.
function(component name version digest)
    set(archive "mingw-w64-ucrt-x86_64-${version}-any.pkg.tar.zst")
    set(package "${cache}/${archive}")
    if(NOT EXISTS "${package}")
        file(DOWNLOAD "https://repo.msys2.org/mingw/ucrt64/${archive}" "${package}"
             EXPECTED_HASH "SHA256=${digest}" TLS_VERIFY ON)
    endif()
    file(SHA256 "${package}" actual)
    if(NOT actual STREQUAL digest)
        message(FATAL_ERROR "Checksum mismatch for ${archive}")
    endif()
    set(members ${ARGN})
    list(TRANSFORM members PREPEND "ucrt64/lib/")
    set(notices "ucrt64/share/licenses/${name}")
    if(name STREQUAL "gc")
        set(notices "ucrt64/share/doc/gc/README.md")
    endif()
    set(extracted "${cache}/${version}")
    file(ARCHIVE_EXTRACT INPUT "${package}" DESTINATION "${extracted}"
         PATTERNS ${members} "${notices}*")
    foreach(member IN LISTS members)
        file(COPY "${extracted}/${member}" DESTINATION "${windows}")
    endforeach()
    file(MAKE_DIRECTORY "${kit}/licenses/${name}")
    if(name STREQUAL "gc")
        file(COPY "${extracted}/${notices}" DESTINATION "${kit}/licenses/${name}")
    else()
        file(COPY "${extracted}/${notices}/" DESTINATION "${kit}/licenses/${name}")
    endif()
endfunction()

set(windows "${kit}/runtime/windows")
file(MAKE_DIRECTORY "${windows}" "${cache}")
component(crt crt-14.0.0.r777.g38da246f8-2
    70e07cad0db01e5f2d8a84a8c30df1704a7e9e470af3eb887d08cdb6648ef8a5
    crt2.o libmingw32.a libmingwex.a libmoldname.a libucrt.a libkernel32.a
    libadvapi32.a libws2_32.a libdbghelp.a libbcrypt.a libcrypt32.a
    libuser32.a libgdi32.a libntdll.a)
component(winpthreads winpthreads-14.0.0.r777.g38da246f8-2
    69f8c86b48ef19de90537423be321ce315bb0342213532b448330a48d1408f79
    libwinpthread.a)
component(compiler-rt compiler-rt-23.1.7-1
    92164121ec864dc22b5e83a24486758027a5cd437bf149356be6fe7f3910aeed
    clang/23/lib/windows/libclang_rt.builtins-x86_64.a)
component(openssl openssl-4.1.1-3
    1359ca71bb15cabd8104a0421eaf88af72e3fbaec56c8789fcb28678908e9a12
    libcrypto.a libssl.a)
component(gc gc-8.2.12-1
    68724a16fccaa9481971a988899178514b2d4df8e84c32997270796839d62645
    libgc.a)

# LLVM emits _fltused references for MSVC objects. UCRT's GNU startup
# objects do not provide that floating-point marker.
execute_process(COMMAND "${source}/executables/llc.exe" -filetype=obj
    -mtriple=x86_64-pc-windows-msvc "${source}/tools/sdk/float.ll"
    -o "${windows}/float.obj" COMMAND_ERROR_IS_FATAL ANY)
