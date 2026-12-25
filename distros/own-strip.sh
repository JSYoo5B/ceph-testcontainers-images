#!/bin/sh
# Remove debug information and unneeded symbols from the programs and shared
# libraries below the current directory. A file that strip cannot read, for
# example one of another architecture, stays as it is.
find . -type f ! -name '*.a' ! -name '*.o' | while IFS= read -r file; do
    if [ "$(head -c 4 "$file" | tail -c 3)" = ELF ]; then
        strip --strip-unneeded "$file" || echo "Not stripped: $file"
    fi
done
