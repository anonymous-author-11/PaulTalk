# Reuse the language examples and reference material from the checkout.
function(section file start end result)
    file(READ "${source}/${file}" contents)
    string(FIND "${contents}" "${start}" first)
    string(FIND "${contents}" "${end}" last)
    if(first LESS 0 OR last LESS_EQUAL first)
        message(FATAL_ERROR "Check the ${start} section of ${file}")
    endif()
    math(EXPR length "${last} - ${first}")
    string(SUBSTRING "${contents}" ${first} ${length} part)
    set(${result} "${part}" PARENT_SCOPE)
endfunction()

section(compiler/README.md "## Imports" "## Running the compiler tests" language)
section(compiler/README.md "## Source layout" "## Development" layout)
file(WRITE "${kit}/compiler/README.md" [=[# PaulTalk compiler

## Building the compiler with PaulTalk

Run **rebuild.cmd** from the SDK folder in a writable location. It builds the
parser generator, generates fresh parser tables, then compiles the driver in
[tools/sdk](../tools/sdk/paultalk.ptalk) and the compiler in this folder.
It produces a development compiler in `bin/rebuilt.exe` and leaves
the distributed compiler alone. The native backend is reused.

]=] "${language}${layout}")
file(READ "${source}/examples/relay/README.md" relay)
string(FIND "${relay}" "## Feed one dashboard" offset)
string(SUBSTRING "${relay}" ${offset} -1 feeds)
file(WRITE "${kit}/examples/relay/README.md" [=[# Relay

## Run

From the SDK folder, run the following command and open
[the dashboard](http://127.0.0.1:8711/). Select a card for history or
pause a feed using its switch. Press Ctrl+C in the terminal to stop.

    bin\ptalk.exe compile examples\relay\main.ptalk --debug -o temp_bin\relay.exe
    .\temp_bin\relay.exe

]=] "${feeds}")

# Make links to contributor-only material point back to the source repository.
file(GLOB_RECURSE guides "${kit}/*.md")
foreach(guide IN LISTS guides)
    if(guide MATCHES "/licenses/")
        continue()
    endif()
    file(READ "${guide}" text)
    set(repo "https://github.com/anonymous-author-11/PaulTalk/blob/main")
    string(REPLACE "](../exhibits/parser_gen.ptalk)" "](../../tools/parser_gen.ptalk)" text "${text}")
    string(REGEX REPLACE "\\]\\((\\.\\./)+(test_modules|prototypes|Design%20Docs|data_files|Coroutine%20Design|Standard%20Library%20Design%20Rules.txt)"
                         "](${repo}/\\2" text "${text}")
    file(WRITE "${guide}" "${text}")
endforeach()
