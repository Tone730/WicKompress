"""Generate shell completion scripts for the CLI.

Scripts are derived from the live argparse parser, so new commands and options
are picked up automatically.  Nothing is written to disk unless the caller
explicitly does so.
"""

from __future__ import annotations

from typing import Iterable

SHELLS = ("bash", "zsh", "fish", "powershell")


def _parser_data(parser) -> tuple[list[str], dict[str, list[str]], list[str]]:
    """Return (subcommands, {subcommand: options}, global options)."""
    subcommands: list[str] = []
    options: dict[str, list[str]] = {}
    globals_: list[str] = []

    def switches(container) -> list[str]:
        found: list[str] = []
        for action in container._actions:  # type: ignore[attr-defined]
            for opt in action.option_strings:
                if opt.startswith("-"):
                    found.append(opt)
        return found

    globals_ = switches(parser)
    for action in parser._actions:  # type: ignore[attr-defined]
        choices = getattr(action, "choices", None)
        if hasattr(action, "choices") and isinstance(choices, dict):
            for name, subparser in choices.items():
                subcommands.append(name)
                options[name] = switches(subparser) + globals_
                for alias_action in subparser._actions:  # type: ignore[attr-defined]
                    alias_choices = getattr(alias_action, "choices", None)
                    if isinstance(alias_choices, dict):
                        for alias_name, alias_parser in alias_choices.items():
                            options.setdefault(alias_name, switches(alias_parser) + globals_)
    return sorted(set(subcommands)), options, globals_


def bash(parser) -> str:
    commands, options, globals_ = _parser_data(parser)
    all_opts = " ".join(sorted(set(globals_ + [o for opts in options.values() for o in opts])))
    return f"""# WicKompress bash completion - source this file from ~/.bashrc
_wickompress() {{
  local cur prev cmd
  COMPREPLY=()
  cur="${{COMP_WORDS[COMP_CWORD]}}"
  prev="${{COMP_WORDS[COMP_CWORD-1]}}"
  cmd=""
  for word in "${{COMP_WORDS[@]:1}}"; do
    case " { ' '.join(commands) } " in *" $word "*) cmd="$word"; break;; esac
  done
  if [[ -z "$cmd" ]]; then
    COMPREPLY=( $(compgen -W "{' '.join(commands)} { ' '.join(globals_) }" -- "$cur") )
  else
    COMPREPLY=( $(compgen -W "{all_opts} {' '.join(commands)}" -- "$cur") )
  fi
  return 0
}}
complete -F _wickompress wickompress
"""


def zsh(parser) -> str:
    commands, _, globals_ = _parser_data(parser)
    return f"""#compdef wickompress
# WicKompress zsh completion - place in a fpath dir (e.g. ~/.zsh/completions/_wickompress)
_wickompress() {{
  local -a commands
  commands=(
{' '.join(f"    '{c}:WicKompress {c} command'" for c in commands)}
  )
  _arguments -C \\
    "1: :->command" \\
    "*::arg:->args"
  case $state in
    command) _describe 'command' commands ;;
    args) _files ;;
  esac
}}
compdef _wickompress wickompress
# global options: {' '.join(globals_)}
"""


def fish(parser) -> str:
    commands, options, globals_ = _parser_data(parser)
    lines = ["# WicKompress fish completion - place in ~/.config/fish/completions/wickompress.fish"]
    for opt in sorted(set(globals_)):
        lines.append(f"complete -c wickompress -l {opt.lstrip('-')} -d 'WicKompress option'")
    for cmd in commands:
        lines.append(f"complete -c wickompress -n '__fish_use_subcommand' -a '{cmd}' -d 'WicKompress {cmd} command'")
        for opt in options.get(cmd, []):
            if opt.startswith("--"):
                lines.append(f"complete -c wickompress -n '__fish_seen_subcommand_from {cmd}' -l {opt[2:]} -d 'option'")
            elif opt.startswith("-") and len(opt) == 2:
                lines.append(f"complete -c wickompress -n '__fish_seen_subcommand_from {cmd}' -s {opt[1:]} -d 'option'")
    return "\n".join(lines) + "\n"


def powershell(parser) -> str:
    commands, options, _ = _parser_data(parser)
    all_cmds = " ".join(f"'{c}'" for c in commands)
    per_cmd = "\n".join(
        f"            '{cmd}' {{ {', '.join(chr(39) + o + chr(39) for o in sorted(set(opts))) } }}"
        for cmd, opts in options.items()
    )
    return f"""# WicKompress PowerShell completion - add to your $PROFILE
Register-ArgumentCompleter -Native -CommandName wickompress -ScriptBlock {{
    param($wordToComplete, $commandAst, $cursorPosition)
    $commands = @({all_cmds})
    $options = @{{
{per_cmd}
    }}
    $words = $commandAst.CommandElements | ForEach-Object {{ $_.ToString() }}
    $cmd = $words | Where-Object {{ $commands -contains $_ }} | Select-Object -First 1
    $candidates = if ($cmd -and $options.ContainsKey($cmd)) {{ $commands + $options[$cmd] }} else {{ $commands }}
    $candidates |
        Where-Object {{ $_ -like "$wordToComplete*" }} |
        ForEach-Object {{ [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $_) }}
}}
"""


def generate(shell: str, parser) -> str:
    """Return a completion script for ``shell``."""
    shell = shell.lower()
    generators = {
        "bash": bash,
        "zsh": zsh,
        "fish": fish,
        "powershell": powershell,
        "pwsh": powershell,
    }
    if shell not in generators:
        raise ValueError(f"Unknown shell {shell!r}; choose one of {', '.join(SHELLS)}")
    return generators[shell](parser)


__all__ = ["SHELLS", "generate", "bash", "zsh", "fish", "powershell"]
