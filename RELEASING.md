# Making a release

For the maintainer. Follow the list from the top; if a step fails, fix the cause and start again. Nothing is published before
step 5.

## 1. Choose the number
[MANUAL.md](MANUAL.md#what-a-version-may-change) says what a new middle and a new last number may change. A fix that can turn a
pass into a fail may go into either, but gets **Measure your boards again** in the changelog.

## 2. Test with KiCad
GitHub's checks skip whatever needs KiCad, so run these on a computer that has it:
- [ ] `ruff check .` and `mypy creepaware`
- [ ] `python -m pytest -rs`: all pass, and none is skipped for want of `pcbnew`, `kicad-cli` or a C compiler
- [ ] The random tests, with numbers not used before, such as `python -m creepaware.tests.test_random_gaps 5000 5200`; also
  `test_nearest`, `test_random_rules`, `test_turned_boards`, `test_damaged_files` and, if the router changed, `test_random_boards`
- [ ] A real board, routed and checked with the last release and with this one: every difference has a reason

## 3. Read the texts
- [ ] The commands under *Try it* in `README.md` give the output shown there
- [ ] `README.md`, `MANUAL.md` and `--help` say the same, and the pictures are up to date
- [ ] No name, mail address, path or board of someone else in the files or in the commit messages since the last release

## 4. Set the version
- [ ] `__version__` in the package's `__init__.py`
- [ ] `CHANGELOG.md`: the lines under *Unreleased* move below `## [0.2.0] - 2027-01-31` (your number, today's date)
- [ ] Open a pull request with this change (`main` takes no direct push), wait until GitHub's checks pass, and merge it
- [ ] Get the merged `main`: `git switch main`, then `git pull`

## 5. Publish
- [ ] `python .github/release_notes.py v0.2.0` prints the changelog's text for this version. Do this first: a pushed tag stays
- [ ] `git tag -a v0.2.0 -m "creepaware 0.2.0"`, then `git push origin v0.2.0`
- [ ] GitHub (`release.yml`) tests the tag and makes a draft under *Releases*. Read it, then publish it. If that fails for a
  reason outside the code, make the release from the tag by hand, with the text from above

## 6. Look at it as a stranger would
- [ ] Clone the tag into a new folder. `python creepaware --version` gives the number, and *Try it* works there

**A mistake after publishing:** never move or reuse a tag. Correct it in a new release. If a release can pass a board that is too
close, say so at the top of its page on GitHub and in the changelog.
