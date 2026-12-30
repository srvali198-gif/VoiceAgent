#!/usr/bin/env bash
# Read-only preflight on the existing Linux systemd host. Save output privately.
set -euo pipefail
base=/opt/callwise
script_dir=$(dirname "$(realpath "$0")")
cd "$base"
for name in dashboard backend gateway voice-engine; do
    systemctl is-active --quiet "callwise-$name"
    test -L "$base/$name"
    target=$(readlink -e "$base/$name")
    [[ "$target" == "$base/releases/"* ]] || exit 1
    printf '%s %s\n' "$name" "$target"
done
python3 "$script_dir/health.py" --idle
