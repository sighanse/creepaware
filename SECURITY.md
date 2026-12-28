# Security

A board may come from someone you don't know. Opening it with these tools must not run code from it, write or replace files
outside `out/` and the places you name in the options or in your `creepaware.toml`, or control the terminal. If a board can do
any of that, please report it **privately**: on the repository's page, *Security*, then *Report a vulnerability*. Leave the
details out of public issues.

Download the tools themselves only from their own repository. A copy that came with someone's board may have been changed; that
goes for its `out/` folder too, which holds the compiled C code.

Say which version you use (`python creepaware --version`) and how to repeat the fault, with the smallest board that shows it.
Support is best effort, no promises. Only the newest version gets fixes.

The tools load boards with KiCad's own `pcbnew` and `kicad-cli`. A fault that shows in KiCad without these tools belongs to
the KiCad project.

A distance that passes although it is too small is a serious fault, but no secret: open an issue (`CONTRIBUTING.md`).
