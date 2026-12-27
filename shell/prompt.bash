# Two-line color prompt for interactive Bash. boxctl adds this file to ~/.bashrc.
# Line 1 shows the user, host, directory, Git branch, file states and commits to push or pull.

# Set __boxctl_git to the Git part of the prompt. The value is empty outside a repository.
__boxctl_prompt() {
  local status=$? line xy branch='' ahead=0 behind=0 out=''
  local untracked='' added='' modified='' renamed='' deleted='' unmerged=''
  # PS1 expansion does not process \[ and \] in variables. Mark colors with the raw bytes.
  local a=$'\001\033[' z=$'m\002'

  while IFS= read -r line; do
    xy=${line:2:2}
    case "$line" in
      '# branch.head (detached)') ;;
      '# branch.head '*) branch=${line#\# branch.head } ;;
      '# branch.ab '*)
        line=${line#\# branch.ab +}
        ahead=${line% -*}
        behind=${line#* -}
        ;;
      '? '*) untracked=1 ;;
      'u '*) unmerged=1 ;;
      '2 '*) renamed=1 ;;
      '1 '*)
        case "$xy" in
          *D*) deleted=1 ;;
          A.) added=1 ;;
          *) modified=1 ;;
        esac
        ;;
    esac
  done < <(GIT_OPTIONAL_LOCKS=0 git status --porcelain=v2 --branch 2>/dev/null)

  [[ -z "$branch" ]] || out+=" ${a}0${z}at ${a}35${z}${branch}"
  [[ -z "$untracked" ]] || out+="${a}37${z} ✱"
  [[ -z "$added" ]] || out+="${a}36${z} ✈"
  [[ -z "$modified" ]] || out+="${a}33${z} ✭"
  [[ -z "$renamed" ]] || out+="${a}34${z} ➦"
  [[ -z "$deleted" ]] || out+="${a}31${z} ✗"
  [[ -z "$unmerged" ]] || out+="${a}35${z} ✂"
  if ((ahead || behind)); then
    out+="${a}0${z} "
    ((ahead == 0)) || out+="${ahead}↑"
    ((behind == 0)) || out+="${behind}↓"
  fi
  __boxctl_git=$out
  return "$status"
}

if [[ $- == *i* && "${TERM:-dumb}" != dumb ]]; then
  # Bash does not expand the value of __boxctl_git again, so a branch name cannot run code.
  PS1='\[\e]0;\u@\h:\w\a\]\[\e[35m\]\u \[\e[0m\]on \[\e[33m\]\h \[\e[0m\]in \[\e[32m\]\w${__boxctl_git}\[\e[0m\]\n\[\e[36m\]\$ \[\e[0m\]'
  if [[ "${PROMPT_COMMAND:-}" != *__boxctl_prompt* ]]; then
    PROMPT_COMMAND="__boxctl_prompt${PROMPT_COMMAND:+; $PROMPT_COMMAND}"
  fi
fi
