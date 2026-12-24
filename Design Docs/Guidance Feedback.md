# Testing guidance

The December 24 test migration moved registration and assertions into
`test_modules/suite`. The testing section of `AGENTS.md` still names the
retired Python unittest modules and their helper methods. Keep `tests.py`
as the command-line entry point. Use the PaulTalk suite's
[contributor guide](../test_modules/suite/README.md) for where to put new
tests, fixtures and runner code.
