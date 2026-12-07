"""Stable output and failure types shared by every command."""
import json
import sys

MISSING = {'REPO_NOT_FOUND', 'FILE_NOT_FOUND', 'ANCHOR_NOT_FOUND', 'TERM_NOT_FOUND',
           'BACKUP_NOT_FOUND', 'CONFIG_MISSING'}
REJECTED = {'CHECK_FAILED', 'RETIRED_ANCHOR', 'RETIRED_CONTENT', 'TARGET_CONFLICT',
            'EXTERNAL_MODIFIED', 'WORKTREE_DIRTY'}


class WikiError(Exception):
    def __init__(self, code, message, hint='', next_command='', details=None):
        super().__init__(message)
        self.code, self.message = code, message
        self.hint, self.next_command, self.details = hint, next_command, details or {}

    @property
    def exit_code(self):
        if self.code in MISSING:
            return 3
        if self.code in REJECTED:
            return 4
        if self.code in {'CLI_ARGS_MISSING', 'CLI_PARSE_ERROR', 'CLI_INPUT_ERROR'}:
            return 2
        return 1


def configure_streams():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')


def emit(command, payload, json_mode, error=None):
    result = {'schema_version': 'agent-wiki/1', 'command': command,
              'status': 'error' if error else payload.pop('status', 'ok'), 'ok': error is None}
    if error:
        result['error'] = {key: getattr(error, key) for key in
                           ('code', 'message', 'hint', 'next_command', 'details')}
        result.update(payload)
    else:
        result.update(payload)
    if json_mode:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif error:
        print('✗ ' + error.message, file=sys.stderr)
        print('Hint: ' + error.hint, file=sys.stderr)
        print('Next: ' + error.next_command, file=sys.stderr)
    else:
        if command == 'doctor':
            print('✓ healthy' if payload['healthy'] else '✗ needs attention')
            print('Targets: %s/%s' % (payload.get('healthy_targets', 0), payload.get('total_targets', 0)))
            for issue in payload.get('issues', []):
                print('- ' + issue['code'] + ': ' + issue['message'])
        elif command in ('term list', 'term-list'):
            for row in payload['terms']:
                print('- %s: %s' % (row['term'], row['rule']))
        elif command == 'rule list':
            for row in payload['rules']:
                print('%s  %s:%s' % (row['anchor'], row['file'], row['line']))
        elif payload.get('log'):
            print(payload['log'])
        else:
            print(payload.get('message') or json.dumps(payload, ensure_ascii=False, indent=2))
        if payload.get('hint'):
            print('Hint: ' + payload['hint'])
        if payload.get('next_command'):
            print('Next: ' + payload['next_command'])
