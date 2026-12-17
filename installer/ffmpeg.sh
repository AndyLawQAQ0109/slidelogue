#!/usr/bin/env bash
# Builds the ffmpeg that the app brings along, for Windows (ffmpeg.exe) or Linux:
#
#     installer/ffmpeg.sh build/ffmpeg            for Windows
#     installer/ffmpeg.sh build/ffmpeg linux      for Linux
#
# Run by the "Build installer" workflow with these packages, for Windows on Ubuntu
# 24.04: gcc-mingw-w64-x86-64-win32 make meson nasm ninja-build pkg-config
# For Linux on Ubuntu 22.04, whose C library is old enough for most systems in use:
# gcc libgnutls28-dev make meson nasm ninja-build pkg-config
#
# It reads everything FFmpeg reads by itself, and AV1 through dav1d. Left out are the
# many other libraries that ready-made builds hold: nearly all are for writing formats
# this app never writes, and the licence of each would have to be passed on.
#
# To update: change a version and its checksum. ffmpeg.org signs its releases,
# videolan.org and github.com/madler/zlib publish the checksums of theirs.
set -euo pipefail

FFMPEG=8.1.4
DAV1D=1.5.5
ZLIB=1.4
TARGET=${2:-windows}
case $TARGET in
    windows) HOST=x86_64-w64-mingw32 PROGRAM=ffmpeg.exe ;;
    linux) PROGRAM=ffmpeg ;;
    *) echo "No such target: $TARGET (windows or linux)" >&2; exit 2 ;;
esac

recipe=$(realpath "$0")
mkdir -p "$1"
out=$(realpath "$1")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/sources"
cd "$work/sources"

get() { # URL SHA-256
    curl --fail --silent --show-error --location --retry 3 --remote-name "$1"
    echo "$2  ${1##*/}" | sha256sum --check
    tar --extract --file "${1##*/}" --directory "$work"
}
get "https://ffmpeg.org/releases/ffmpeg-$FFMPEG.tar.xz" \
    8155bdaf6640bfcec206d543a152832d1737a225eb64edf7d9e4f912f0f04bac
get "https://downloads.videolan.org/pub/videolan/dav1d/$DAV1D/dav1d-$DAV1D.tar.xz" \
    ca96b1d0ba3f01f55de7231d775892b64994ba061aaeeaaa4f662a390b3abf9e
get "https://github.com/madler/zlib/releases/download/v$ZLIB/zlib-$ZLIB.tar.xz" \
    4f11c512053d7bab8d9e9b89bde3575add3e4c50a383b42ef6cb837035fc5a7c

# Both go in here, to be built into the program.
libraries=$work/libraries
mkdir -p "$libraries/include" "$libraries/lib"

cd "$work/zlib-$ZLIB"
if [ "$TARGET" = windows ]; then
    make -j"$(nproc)" -f win32/Makefile.gcc PREFIX=$HOST- libz.a
else
    ./configure --static
    make -j"$(nproc)" libz.a
fi
cp zlib.h zconf.h "$libraries/include"
cp libz.a "$libraries/lib"

cd "$work/dav1d-$DAV1D"
cross=()
[ "$TARGET" = windows ] && cross=(--cross-file "package/crossfiles/$HOST.meson")
meson setup build "${cross[@]}" --prefix "$libraries" \
    --libdir lib --buildtype release --default-library static \
    -Denable_tools=false -Denable_tests=false
ninja -C build install

cd "$work/ffmpeg-$FFMPEG"
# Nothing it happens to find on this computer, only what is named here. For https,
# which yt-dlp leaves to ffmpeg for some streams, it uses what the system has:
# schannel, the part of Windows for it, or on Linux GnuTLS (LGPL 2.1 or later),
# which every desktop system has and which is not passed on.
if [ "$TARGET" = windows ]; then
    PKG_CONFIG_LIBDIR=$libraries/lib/pkgconfig ./configure \
        --enable-cross-compile --cross-prefix=$HOST- --target-os=mingw32 --arch=x86_64 \
        --pkg-config=pkg-config --pkg-config-flags=--static \
        --extra-cflags="-I$libraries/include" --extra-ldflags="-static -L$libraries/lib" \
        --disable-autodetect --enable-w32threads --enable-schannel --enable-zlib \
        --enable-libdav1d \
        --disable-avdevice --disable-doc --disable-debug --disable-programs --enable-ffmpeg \
        | tee configured.txt
else
    # Only static libraries are in $libraries, so zlib and dav1d go into the program;
    # GnuTLS is the system's own.
    PKG_CONFIG_PATH=$libraries/lib/pkgconfig ./configure \
        --pkg-config=pkg-config \
        --extra-cflags="-I$libraries/include" --extra-ldflags="-L$libraries/lib" \
        --disable-autodetect --enable-pthreads --enable-gnutls --enable-zlib \
        --enable-libdav1d \
        --disable-avdevice --disable-doc --disable-debug --disable-programs --enable-ffmpeg \
        | tee configured.txt
fi
grep --quiet "^License: LGPL version 2.1 or later$" configured.txt
make -j"$(nproc)" "$PROGRAM"
if [ "$TARGET" = linux ]; then
    strip "$PROGRAM"
    # Nothing else of this computer's than the C library and GnuTLS with what it needs.
    if ldd "$PROGRAM" | grep --quiet -E "libz\.so|libdav1d"; then
        echo "zlib or dav1d is not built in." >&2
        exit 1
    fi
fi

cp "$PROGRAM" "$out"
part() { # TITLE FILE...
    printf '\n%s\n%s\n\n' "$1" "$(printf '%*s' 78 '' | tr ' ' -)"
    shift
    cat "$@"
}
{
    echo "$PROGRAM is made from the parts below by installer/ffmpeg.sh in the source of"
    echo "this app, without changes. FFmpeg as a whole is under the LGPL, version 2.1 or later."
    echo
    (cd "$work/sources" && printf '%s\n' *)
    part "FFmpeg $FFMPEG, https://ffmpeg.org" LICENSE.md COPYING.LGPLv2.1
    part "dav1d $DAV1D, https://code.videolan.org/videolan/dav1d" "$work/dav1d-$DAV1D/COPYING"
    part "zlib $ZLIB, https://zlib.net" "$work/zlib-$ZLIB/LICENSE"
    if [ "$TARGET" = windows ]; then
        # The rest of that file is about compilers that are not used here.
        sed -n '/^GCC RUNTIME LIBRARY EXCEPTION$/,/^requirements of the license of GCC\.$/p' \
            /usr/share/doc/gcc-mingw-w64-base/copyright > "$work/gcc.txt"
        grep --quiet "under terms of your choice" "$work/gcc.txt"
        part "MinGW-w64, https://www.mingw-w64.org" /usr/share/doc/mingw-w64-common/copyright
        part "The runtime library of GCC, https://gcc.gnu.org" "$work/gcc.txt"
    fi
} > "$out/LICENSES.txt"
# Passed on beside the installer, as the LGPL asks.
cp "$recipe" "$work/sources"
tar --create --file "$out/ffmpeg-sources.tar" --directory "$work/sources" .
# Lets build.py tell whether this ffmpeg is the one the recipe makes.
sha256sum < "$recipe" | cut -d ' ' -f 1 > "$out/recipe.sha256"
