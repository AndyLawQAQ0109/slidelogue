# Contributing

Reports of what goes wrong are the most useful help there is: please
[open an issue](https://github.com/AndyLawQAQ0109/slidelogue/issues/new/choose). A security
problem goes [another way](SECURITY.md).

Please follow our [code of conduct](CODE_OF_CONDUCT.md).

## Changing the code

For anything larger than a small fix, please open an issue first, so that no work is
wasted on something that does not fit.

1. Set it up as in [Run from source](docs/DEVELOPMENT.md#run-from-source).
2. Make the change on a branch, with a test for it where one is possible.
3. Run the [tests](docs/DEVELOPMENT.md#tests).
4. Open a pull request that says what was wrong or missing and what is different now. The
   tests run on it for Windows and Linux, and both have to pass.

Some things to know:

- **Slides** are found by `slidelogue/keyframes.py`. Saving one image too many is better
  than losing a slide, so a change that merges more needs tests that show no slide is lost.
- **Transcription** is all in `slidelogue/transcriber.py`, with faster-whisper as the only
  engine. A second one would make the installer much larger, and every change would need
  testing twice.
- **The internet.** The app contacts nothing that [docs/PRIVACY.md](docs/PRIVACY.md) does not
  list. If a change adds something, say so in the issue, and update that file with it.
- **New packages** have to be free to pass on with the app, so nothing under the GPL. They go
  into `requirements.txt` and, with exact versions, `installer/requirements.txt`.
- The interface, the documents and the code are in English.

By contributing you agree that your work is under the [Apache License 2.0](LICENSE), like the
rest. You may add yourself to [AUTHORS](AUTHORS).

## Making a release

For maintainers:

1. Set the version in `slidelogue/__init__.py`, and describe it under a heading with the same
   number in [CHANGELOG.md](CHANGELOG.md). A test checks that it is there.
2. Once that is merged, push a tag such as `v0.2.0`. GitHub builds the installer and the Linux
   package and drafts a release, with that part of the changelog as its text.
3. Download both from the draft and try them, then publish it. Leave `ffmpeg-sources.tar` in:
   FFmpeg's licence asks for its source to be offered too.
4. After publishing, update the README download links, version label and example
   filenames in a documentation PR. Verify both buttons against the published
   assets and check the GIF if the interface changed.
