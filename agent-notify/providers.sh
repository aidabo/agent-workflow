# Source this: the AI CLI list from providers.conf (read by src/agent_workflow/providers.py, the one reader).
_providers_py="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../src/agent_workflow/providers.py"
provider_names() { python3 "$_providers_py" names; }
# "claude, codex, or deepseek" (words such as "all" may be given to go first)
provider_names_or() { { printf '%s\n' "$@"; provider_names; } | awk 'NF {a[n++]=$1} END {for (i = 0; i < n; i++) printf "%s%s", a[i], (i < n-2 ? ", " : (i == n-2 ? ", or " : "\n"))}'; }
is_provider() { [[ -n "${1:-}" ]] && provider_names | grep -qxF -- "$1"; }
# Default cross-reviewers for a PR by this author, space-separated.
default_reviewers_for() { python3 "$_providers_py" reviewers "$1"; }
