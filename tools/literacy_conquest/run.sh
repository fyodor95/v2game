#!/usr/bin/env bash
set -euo pipefail

tool_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo_root=$(cd -- "$tool_dir/../.." && pwd)
install_root="${XDG_DATA_HOME:-$HOME/.local/share}/v2game/ubuntu-wine/prefix/drive_c"
save="$install_root/v2game-userdata/save games/save.v2"
game_root="$repo_root"
if [[ -f "$install_root/v2game/common/cb_types.txt" ]]; then
    game_root="$install_root/v2game"
fi
output="$PWD/literacy-conquest.md"
args=()
while (($#)); do
    case "$1" in
        --help|-h)
            cat <<'HELP'
run.sh [--save ФАЙЛ] [--game-root КАТАЛОГ] [--output ФАЙЛ] [--top 50]
       [--civilized auto|yes|no] [--nationalism-imperialism yes|no]
       [--war-policy jingoism|pro_military|anti_military|pacifism]

По умолчанию используются save.v2 из профиля Wine и данные установленной игры.
Если установленная игра отсутствует, используются данные репозитория.
Таблица записывается в literacy-conquest.md текущего каталога.
HELP
            exit 0 ;;
        --save|--game-root|--output)
            if (($# < 2)); then printf 'Отсутствует значение %s\n' "$1" >&2; exit 2; fi
            case "$1" in
                --save) save=$2 ;;
                --game-root) game_root=$2 ;;
                --output) output=$2 ;;
            esac
            shift 2 ;;
        --top|--civilized|--nationalism-imperialism|--war-policy)
            if (($# < 2)); then printf 'Отсутствует значение %s\n' "$1" >&2; exit 2; fi
            args+=("$1" "$2")
            shift 2 ;;
        *) printf 'Неизвестный параметр %s\n' "$1" >&2; exit 2 ;;
    esac
done
if [[ "$output" -ef "$save" || "$output" == *.v2 || -d "$output" ]]; then
    printf 'Укажите отдельный выходной Markdown-файл.\n' >&2
    exit 2
fi

cache="${XDG_CACHE_HOME:-$HOME/.cache}/v2game-literacy"
mkdir -p -- "$cache"
scratch=$(mktemp -d)
temporary_output=
trap 'rm -rf -- "$scratch"; if [[ -n "$temporary_output" ]]; then rm -f -- "$temporary_output"; fi' EXIT
compiler="${CXX:-c++}"
compiler_path=$(command -v -- "$compiler")
build_key=$(cd -- "$tool_dir" && sha256sum main.cpp clausewitz.hpp)
build_key=$(printf '%s\n' "$tool_dir" "$compiler_path" "$build_key" | sha256sum)
binary="$cache/${build_key%% *}"
if [[ ! -x "$binary" ]]; then
    temporary_binary=$(mktemp --tmpdir="$cache")
    if ! "$compiler" -std=c++20 -O2 -Wall -Wextra -Wpedantic "$tool_dir/main.cpp" -o "$temporary_binary"; then
        rm -f -- "$temporary_binary"
        exit 1
    fi
    mv -fT -- "$temporary_binary" "$binary"
fi

# Хеш и расчёт относятся к одной копии, даже если исходный save.v2 заменили.
before=$(stat -Lc '%d %i %s %y %z' -- "$save")
cp --reflink=auto -- "$save" "$scratch/snapshot.v2"
if [[ "$before" != "$(stat -Lc '%d %i %s %y %z' -- "$save")" ]]; then
    printf 'Сейв изменился при чтении. Повторите запуск.\n' >&2
    exit 1
fi
hash=$(sha256sum -- "$scratch/snapshot.v2")
temporary_output=$(mktemp -- "$(dirname -- "$output")/.literacy-conquest.XXXXXXXX")
"$binary" "$scratch/snapshot.v2" "$game_root" "${hash%% *}" "$(basename -- "$save")" "$temporary_output" "${args[@]}"
mv -fT -- "$temporary_output" "$output"
temporary_output=
printf '%s\n' "$output"
