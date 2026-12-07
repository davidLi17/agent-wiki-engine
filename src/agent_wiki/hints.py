"""Spelling suggestions and shell-safe public commands."""
import difflib
import os
import re
import shlex


def public_command(args, windows=None):
    windows = os.name == 'nt' if windows is None else windows
    def quote(value):
        value = str(value)
        if windows:
            return value if re.fullmatch(r'[A-Za-z0-9_./:=\\-]+', value) else "'" + value.replace("'", "''") + "'"
        return shlex.quote(value)
    return ' '.join(quote(value) for value in ['agent-wiki', *args])


def parser_context(parser, args):
    current, layers, choices = parser, [], []
    for token in args:
        sub = next((a for a in current._actions if hasattr(a, 'choices') and isinstance(a.choices, dict)), None)
        if sub and token in sub.choices:
            layers.append(token)
            current = sub.choices[token]
    choices.extend(parser._option_string_actions)
    choices.extend(current._option_string_actions)
    sub = next((a for a in current._actions if hasattr(a, 'choices') and isinstance(a.choices, dict)), None)
    if sub:
        choices.extend(sub.choices)
    return current, layers, choices


def parse_hint(parser, args, message):
    current, layers, choices = parser_context(parser, args)
    explicit = [a for a in args if a in ('--json', '--text')]
    help_args = [*layers, '--help', *explicit]
    # Retain repo/home selection in a corrected command, and values after '=' verbatim.
    match = re.search(r"invalid choice: '([^']+)'", message)
    token = match[1] if match else None
    if token is None and 'unrecognized arguments:' in message:
        token = message.split('unrecognized arguments:', 1)[1].strip().split()[0]
    if token is None:
        return '查看当前命令的必需参数和用法。', public_command(help_args), {'usage': current.format_usage().strip()}
    key, equal, value = token.partition('=')
    same_kind = sorted({c for c in choices if c.startswith('-') == key.startswith('-')})
    candidates = difflib.get_close_matches(key, same_kind, n=3, cutoff=0.6)
    ranked = sorted(((c, difflib.SequenceMatcher(None, key, c).ratio()) for c in candidates),
                    key=lambda item: (-item[1], item[0]))
    details = {'argument': token, 'suggestions': []}
    for candidate, score in ranked:
        corrected = list(args)
        index = next((i for i, a in enumerate(corrected) if a == token), None)
        if index is not None:
            corrected[index] = candidate + (equal + value if equal else '')
        details['suggestions'].append({'value': candidate, 'score': round(score, 2),
                                       'command': public_command(corrected)})
    confident = ranked and ranked[0][1] >= 0.8 and (len(ranked) == 1 or ranked[0][1] - ranked[1][1] >= 0.1 - 1e-12)
    if confident:
        details['suggestion'] = ranked[0][0]
        return '请核对建议的拼写后重新执行。', details['suggestions'][0]['command'], details
    return '候选拼写接近；请查看当前层级帮助。', public_command(help_args), details
