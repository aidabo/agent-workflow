# Source this: reads the AI CLI list from providers.conf next to this file.
_providers_conf="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/providers.conf"
provider_names() { awk '!/^#/ && NF {print $1}' "$_providers_conf"; }
# "claude, codex, or deepseek" (words such as "all" may be given to go first)
provider_names_or() { { printf '%s\n' "$@"; provider_names; } | awk 'NF {a[n++]=$1} END {for (i = 0; i < n; i++) printf "%s%s", a[i], (i < n-2 ? ", " : (i == n-2 ? ", or " : "\n"))}'; }
is_provider() { [[ -n "${1:-}" ]] && provider_names | grep -qxF -- "$1"; }
