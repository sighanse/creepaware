# Making a release

For the maintainer. Follow the list from the top; if a step fails, fix the cause and start again. Nothing is published before
step 5.

## 1. Choose the number
[MANUAL.md](MANUAL.md#what-a-version-may-change) says what a new middle and a new last number may change. A fix that can turn a
pass into a fail may go into either, but gets **Measure your boards again** in the changelog.

## 2. Test with KiCad
GitHub's checks skip whatever needs KiCad, so run these on a computer that has it:
- [ ] `python .github/release_checks.py`: ruff, mypy, all tests and the random boards, with numbers of this version's own.
  About half an hour; it ends with "all is well", or names the file with the output of what failed. `test_damaged_files` also stops
  it for damages after which fewer places are too close: look at each
- [ ] A real board, routed and checked with the last release and with this one: every difference has a reason

## 3. Read the texts
- [ ] The commands under *Try it* in `README.md` give the output shown there
- [ ] `README.md`, `MANUAL.md` and `--help` say the same, and the pictures are up to date
- [ ] No name, mail address, path or board of someone else in the files or in the commit messages since the last release

## 4. Set the version
- [ ] `__version__` in the package's `__init__.py`
- [ ] `CHANGELOG.md`: the lines under *Unreleased* move below `## [X.Y.Z] - YYYY-MM-DD` (your number, today's date)
- [ ] Open a pull request with this change (`main` takes no direct push), wait until GitHub's checks pass, and merge it
- [ ] Get the merged `main`: `git switch main`, then `git pull`

## 5. Publish
- [ ] `python .github/release_notes.py vX.Y.Z` prints the changelog's text for this version. Do this first: a pushed tag stays
- [ ] `git tag -a vX.Y.Z -m "creepaware X.Y.Z"`, then `git push origin vX.Y.Z`
- [ ] GitHub (`release.yml`) tests the tag and makes a draft under *Releases*, with `creepaware-X.Y.Z.zip` attached. Read it, then
  publish it: from then on neither the tag nor the zip can change. If that fails for a reason outside the code, make the
  release from the tag by hand, with the text from above and the zip from `python .github/release_zip.py vX.Y.Z out`

## 6. Look at it as a stranger would
- [ ] Download the zip into a new folder and unpack it. `python creepaware --version` gives the number, and *Try it* works there
- [ ] `gh release verify-asset vX.Y.Z creepaware-X.Y.Z.zip` says that the zip is the published one

**A mistake after publishing:** never move or reuse a tag. Correct it in a new release. If a release can pass a board that is too
close, say so at the top of its page on GitHub and in the changelog.
