#!/usr/bin/env bash
# Build in place against the site's installed Linux FsdbReader SDK.
set -euo pipefail
fail() { printf '%s\n' "$*" >&2; exit 1; }
[[ $# -le 1 ]] || fail 'Usage: bash build.sh [/absolute/path/to/rtl-lens-fsdb]'
src=$(cd -- "$(dirname -- "$0")" && pwd -P)
target=${1:-"$src/build/rtl-lens-fsdb"}
[[ $target = /* && ! -d $target ]] || fail 'Choose an absolute executable file path.'
verdi=${VERDI_HOME:-${NOVAS_HOME:-}}
sdk=${FSDB_READER_HOME:-$verdi/share/FsdbReader}
[[ -n $verdi || -n ${FSDB_READER_HOME:-} ]] || fail 'Set VERDI_HOME or FSDB_READER_HOME.'
[[ -d $sdk ]] || fail 'FsdbReader missing. Check VERDI_HOME or FSDB_READER_HOME.'
sdk=$(cd -- "$sdk" && pwd -P)
include=$sdk
[[ -r $include/ffrAPI.h ]] || include="$sdk/include"
[[ -r $include/ffrAPI.h ]] || fail 'Missing FsdbReader development header ffrAPI.h.'
lib=
for dir in "$sdk/linux64" "$sdk/LINUX64"; do
    if [[ -f $dir/libnffr.so && -f $dir/libnsys.so ]]; then
        lib=$dir
        break
    fi
done
[[ -n $lib ]] || fail 'Expected libnffr.so and libnsys.so together in linux64/ or LINUX64/.'
cxx=${CXX:-g++}
command -v "$cxx" >/dev/null || fail 'Set CXX to a C++17 compiler.'
mkdir -p -- "$(dirname -- "$target")"
tmp=$(mktemp "$target.XXXXXX")
trap 'rm -f -- "$tmp"' EXIT
"$cxx" -m64 -DLINUX -std=c++17 -O2 -Wall -Wextra -isystem "$include" "$src/reader.cpp" \
    -L"$lib" -Wl,-rpath,"$lib" -Wl,--no-as-needed -lnffr -lnsys \
    -pthread -ldl -lrt -lm -lz -Wl,--as-needed -o "$tmp"
chmod 755 "$tmp"
mv -f -- "$tmp" "$target"
printf '%s\n' "$target"
