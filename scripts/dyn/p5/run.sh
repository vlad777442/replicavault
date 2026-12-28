#!/usr/bin/env bash
# Phase 5, node0: a python driver of this directory as root in the installed build's environment
. "$(dirname "$(readlink -f "$0")")/guard.sh"
H=$(dirname "$(readlink -f "$0")"); . "$H/../../eval/deploy/files/rv-env"
s=$1; shift
exec sudo -E env PATH="$PATH" PYTHONPATH="$PYTHONPATH" LD_LIBRARY_PATH="$LD_LIBRARY_PATH" python3 -u "$H/$s" "$@"
