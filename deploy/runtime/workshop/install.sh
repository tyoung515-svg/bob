#!/usr/bin/env bash
# install.sh <folder>: unpacks the pinned tools of the Builder's workshop. Runs only while the image is built.
# Everything lies under /opt/bob, because an update carries Bob's own folder and not the system's packages.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
to=$1
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$to/bin" "$to/cc/private" "$to/typescript/node_modules/@typescript"

grep -v '^#' "$here/pins.txt" | while read -r _ _ sha _ address; do
    printf '%s\0%s\0%s\0' "$address" "$sha" "$work/${address##*/}"
done | xargs -0 -n 3 -P 8 fetch-checked

while read -r name version _ _ address; do
    [[ $name != '#'* ]] || continue
    file=$work/${address##*/}
    case $name in
        node) mkdir "$to/node"; tar -xJf "$file" -C "$to/node" --strip-components=1 --no-same-owner ;;
        typescript | typescript-linux-x64)
            folder=$to/typescript/node_modules/$([[ $name == typescript ]] || echo @typescript/)$name
            mkdir -p "$folder"; tar -xzf "$file" -C "$folder" --strip-components=1 --no-same-owner ;;
        ripgrep) mkdir "$to/ripgrep"; tar -xzf "$file" -C "$to/ripgrep" --strip-components=1 --no-same-owner ;;
        make) mkdir "$work/make"; tar -xzf "$file" -C "$work/make" --strip-components=1 --no-same-owner ;;
        deb:*) dpkg-deb -x "$file" "$work/deb" ;;
        *) echo "install.sh does not know $name $version" >&2; exit 1 ;;
    esac
    rm -f -- "$file"
done < "$here/pins.txt"

# Node: other machines' OpenSSL headers and the manual are 60 MB nobody here can use.
find "$to/node/include/node/openssl/archs" -mindepth 1 -maxdepth 1 ! -name linux-x86_64 -exec rm -rf {} +
rm -rf -- "$to/node/share" "$to/node/CHANGELOG.md" "$to/ripgrep/complete" "$to/ripgrep/doc"

# The C compiler with its own headers and libraries, so that nothing has to be in the system.
# Its helper libraries lie apart: a program that is built must never load them or this glibc.
deb=$work/deb
mkdir -p "$to/cc/usr"
for library in isl mpc mpfr gmp jansson bfd opcodes ctf sframe cc1; do
    cp -P "$deb"/usr/lib/x86_64-linux-gnu/lib"$library"[-.]*so* "$to/cc/private/"
    rm -f "$deb"/usr/lib/x86_64-linux-gnu/lib"$library"[-.]*so*
done
cp -a "$deb/usr/bin" "$deb/usr/include" "$deb/usr/lib" "$deb/usr/libexec" "$to/cc/usr/"
if [[ -d $deb/usr/lib64 ]]; then cp -a "$deb/usr/lib64" "$to/cc/usr/"; fi
ln -s usr/lib "$to/cc/lib"
ln -s usr/lib64 "$to/cc/lib64"
mkdir -p "$to/cc/licenses"
for text in "$deb"/usr/share/doc/*/copyright; do
    if [[ -f $text ]]; then cp "$text" "$to/cc/licenses/$(basename "$(dirname "$text")").txt"; fi
done
# GCC's and binutils' packages point to texts in packages that are not taken; the same texts are in the base image.
cp /usr/share/doc/gcc-14-base/copyright "$to/cc/licenses/gcc.txt"
cp /usr/share/common-licenses/{GPL-2,GPL-3,LGPL-2.1,LGPL-3} "$to/cc/licenses/"
# Left out to stay under 400 MB: whole-program optimizing, memory checkers, coverage, a second linker,
# character sets, and the large libraries for programs that carry everything inside (-static).
rm -rf -- "$to"/cc/usr/libexec/gcc/x86_64-linux-gnu/13/lto1 "$to"/cc/usr/lib/gcc/x86_64-linux-gnu/13/lib{a,hwa,l,t,ub}san* \
    "$to/cc/usr/lib/x86_64-linux-gnu/gconv" "$to/cc/usr/lib/locale" "$to"/cc/usr/bin/*-{lto-dump,dwp,gprof,gprofng,gcov,gcov-dump,gcov-tool,ld.gold,gold,gp-*}* \
    "$to"/cc/usr/lib/x86_64-linux-gnu/lib{c,m-2.39,mvec,crypt}.a \
    "$to"/cc/usr/lib/gcc/x86_64-linux-gnu/13/lib{stdc++,stdc++fs,stdc++exp,supc++,gomp,itm,quadmath}.a
find "$to/cc" -xtype l -delete

cp -a "$here/bin/." "$to/bin/"
cp -a "$here/etc" "$to/etc"
chmod 0755 "$to"/bin/*
for name in node npm npx; do ln -s "../node/bin/$name" "$to/bin/$name"; done
ln -s ../ripgrep/rg "$to/bin/rg"
ln -s ../typescript/node_modules/typescript/bin/tsc "$to/bin/tsc"
for name in gcc c++ g++ cpp ld as ar nm ranlib strip objcopy objdump readelf; do ln -s cc "$to/bin/$name"; done
ln -s python "$to/bin/python3"
ln -s pip "$to/bin/pip3"

# Ubuntu's make starts programs with a call that the fence of a command forbids, so make is built without it.
export PATH=$to/bin:$PATH
(cd "$work/make" && ./configure --quiet --disable-posix-spawn --disable-nls --disable-dependency-tracking --without-guile && sh build.sh)
install -D -m 0755 "$work/make/make" "$to/make/make"
install -m 0644 "$work/make/COPYING" "$to/make/COPYING"
ln -s ../make/make "$to/bin/make"
